"""课程成员管理接口与权限边界测试。"""

from contextlib import contextmanager
from datetime import UTC, datetime
import time
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from app import auth, auth_routes, course_member_routes, course_members, courses, models, permissions
from app.courses import CourseRole
from app.engine import EngineUnavailable
from app.main import app
from app.permissions import CourseAction

ORIGIN = "http://127.0.0.1:5173"
COOKIE = auth_routes.get_auth_cookie_name()
PASSWORD = "fixture-password-123"
WRITE_HEADERS = {"Origin": ORIGIN}


@pytest.fixture
def member_api(engine, monkeypatch):
    """让认证和成员路由都使用当前测试的隔离 SQLite 引擎。"""
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    monkeypatch.setattr(course_member_routes, "get_engine", lambda: engine)
    return engine


def create_account(engine, username, *, active=True, can_create_course=False):
    identity = auth.create_account(engine, username, PASSWORD)
    with engine.begin() as connection:
        connection.execute(
            models.users.update().where(models.users.c.id == identity.id).values(
                is_active=active, can_create_course=can_create_course,
            )
        )
    return identity


def create_course(engine, teacher):
    return courses.create_course(engine, teacher.id, f"合成成员课程 {uuid4().hex[:8]}")


def add_member(engine, course_id, teacher, role, username=None):
    member = create_account(engine, username or f"member-{uuid4().hex[:8]}")
    courses.grant_course_role(engine, course_id, member.id, role, teacher.id)
    return member


@contextmanager
def signed_in(engine, identity):
    session = auth.start_session(engine, identity.username, PASSWORD)
    assert session is not None
    with TestClient(app, base_url=ORIGIN) as client:
        client.cookies.set(COOKIE, session[1], path="/api")
        yield client


def timestamp_value(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed


def member_count(engine, course_id):
    with engine.connect() as connection:
        return connection.execute(
            sa.select(sa.func.count()).select_from(models.course_members).where(
                models.course_members.c.course_id == course_id,
            )
        ).scalar_one()


def member_url(course_id):
    return f"/api/courses/{course_id}/members"


def assert_error(response, status, code):
    assert response.status_code == status
    assert response.json() == {"detail": {"code": code}}
    assert response.headers["cache-control"] == "no-store"


def call_all_member_endpoints(client, course_id, target_id):
    return [
        client.get(member_url(course_id)),
        client.get(f"{member_url(course_id)}/lookup", params={"username": "fixture-target"}),
        client.post(
            member_url(course_id), headers=WRITE_HEADERS,
            json={"user_id": str(target_id), "role": "student"},
        ),
        client.delete(f"{member_url(course_id)}/{target_id}", headers=WRITE_HEADERS),
    ]


def test_teacher_lists_complete_members_in_stable_role_and_name_order(member_api):
    engine = member_api
    teacher = create_account(engine, "teacher-list", can_create_course=True)
    course_id = create_course(engine, teacher)
    add_member(engine, course_id, teacher, CourseRole.TA, "ta-z")
    add_member(engine, course_id, teacher, CourseRole.TA, "ta-a")
    add_member(engine, course_id, teacher, CourseRole.STUDENT, "student-a")

    fixed = datetime(2026, 1, 1, 8, 0, tzinfo=UTC)
    with engine.begin() as connection:
        connection.execute(
            models.course_members.update().where(
                models.course_members.c.course_id == course_id,
            ).values(created_at=fixed, updated_at=fixed)
        )

    with signed_in(engine, teacher) as client:
        response = client.get(member_url(course_id))

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    items = response.json()["items"]
    assert [item["username"] for item in items] == [
        "teacher-list", "ta-a", "ta-z", "student-a",
    ]
    assert [item["role"] for item in items] == ["teacher", "ta", "ta", "student"]
    assert set(items[0]) == {"user_id", "username", "role", "created_at", "updated_at"}


def test_lookup_is_exact_trimmed_and_rejects_unknown_disabled_and_invalid_input(member_api):
    engine = member_api
    teacher = create_account(engine, "teacher-lookup", can_create_course=True)
    course_id = create_course(engine, teacher)
    target = create_account(engine, "target-user")
    disabled = create_account(engine, "disabled-user", active=False)

    with signed_in(engine, teacher) as client:
        found = client.get(f"{member_url(course_id)}/lookup", params={"username": "  target-user  "})
        assert found.status_code == 200
        assert found.headers["cache-control"] == "no-store"
        assert found.json() == {"id": str(target.id), "username": "target-user"}

        for username in ("missing-user", disabled.username):
            assert_error(
                client.get(f"{member_url(course_id)}/lookup", params={"username": username}),
                404, "USER_NOT_FOUND",
            )

        for username in ("", "   ", "x" * 129, "bad\x00user"):
            assert_error(
                client.get(f"{member_url(course_id)}/lookup", params={"username": username}),
                422, "INVALID_REQUEST",
            )
        assert_error(client.get(f"{member_url(course_id)}/lookup"), 422, "INVALID_REQUEST")
        assert_error(client.get("/api/courses/not-a-uuid/members/lookup", params={"username": "target-user"}),
                     422, "INVALID_REQUEST")


def test_grant_student_and_ta_takes_effect_immediately(member_api):
    engine = member_api
    teacher = create_account(engine, "teacher-grant", can_create_course=True)
    course_id = create_course(engine, teacher)
    student = create_account(engine, "student-grant")
    assistant = create_account(engine, "assistant-grant")

    with signed_in(engine, teacher) as client:
        student_response = client.post(
            member_url(course_id), headers=WRITE_HEADERS,
            json={"user_id": str(student.id), "role": "student"},
        )
        assert student_response.status_code == 201
        assert student_response.headers["cache-control"] == "no-store"
        assert student_response.json()["role"] == "student"
        assert student_response.json()["username"] == "student-grant"

        assistant_response = client.post(
            member_url(course_id), headers=WRITE_HEADERS,
            json={"user_id": str(assistant.id), "role": "ta"},
        )
        assert assistant_response.status_code == 201
        assert assistant_response.json()["role"] == "ta"
        assert assistant_response.json()["username"] == "assistant-grant"

        listed = client.get(member_url(course_id)).json()["items"]
        assert {item["username"] for item in listed} == {
            "teacher-grant", "student-grant", "assistant-grant",
        }

    assert permissions.require_course_permission(
        engine, student, course_id, CourseAction.VIDEO_PLAY_PUBLISHED,
    ) is CourseRole.STUDENT
    assert permissions.require_course_permission(
        engine, assistant, course_id, CourseAction.VIDEO_VIEW_UPLOADED,
    ) is CourseRole.TA
    with pytest.raises(courses.PermissionDenied):
        permissions.require_course_permission(engine, student, course_id, CourseAction.VIDEO_VIEW_UPLOADED)
    with pytest.raises(courses.PermissionDenied):
        permissions.require_course_permission(engine, assistant, course_id, CourseAction.VIDEO_PLAY_PUBLISHED)


def test_grant_updates_existing_member_role_without_duplicate_rows(member_api):
    engine = member_api
    teacher = create_account(engine, "teacher-adjust", can_create_course=True)
    course_id = create_course(engine, teacher)
    account = create_account(engine, "account-adjust")

    with signed_in(engine, teacher) as client:
        created = client.post(
            member_url(course_id), headers=WRITE_HEADERS,
            json={"user_id": str(account.id), "role": "student"},
        )
        assert created.status_code == 201
        created_body = created.json()
        time.sleep(0.01)

        promoted = client.post(
            member_url(course_id), headers=WRITE_HEADERS,
            json={"user_id": str(account.id), "role": "ta"},
        )
        assert promoted.status_code == 200
        promoted_body = promoted.json()
        assert promoted_body["role"] == "ta"
        assert timestamp_value(promoted_body["created_at"]) == timestamp_value(created_body["created_at"])
        assert timestamp_value(promoted_body["updated_at"]) > timestamp_value(created_body["updated_at"])
        assert member_count(engine, course_id) == 2

        time.sleep(0.01)
        demoted = client.post(
            member_url(course_id), headers=WRITE_HEADERS,
            json={"user_id": str(account.id), "role": "student"},
        )
        assert demoted.status_code == 200
        assert demoted.json()["role"] == "student"
        assert timestamp_value(demoted.json()["updated_at"]) > timestamp_value(promoted_body["updated_at"])
        assert member_count(engine, course_id) == 2


@pytest.mark.parametrize(
    ("role", "allowed_action"),
    [(CourseRole.STUDENT, CourseAction.VIDEO_PLAY_PUBLISHED), (CourseRole.TA, CourseAction.VIDEO_VIEW_UPLOADED)],
)
def test_revoke_removes_current_course_access_and_preserves_other_courses(
    member_api, role, allowed_action,
):
    engine = member_api
    teacher = create_account(engine, f"teacher-revoke-{role.value}", can_create_course=True)
    first_course = create_course(engine, teacher)
    second_course = create_course(engine, teacher)
    account = create_account(engine, f"account-revoke-{role.value}")
    courses.grant_course_role(engine, first_course, account.id, role, teacher.id)
    courses.grant_course_role(engine, second_course, account.id, role, teacher.id)

    with signed_in(engine, teacher) as client:
        response = client.delete(f"{member_url(first_course)}/{account.id}", headers=WRITE_HEADERS)

    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"
    assert member_count(engine, first_course) == 1
    with signed_in(engine, teacher) as client:
        first_members = client.get(member_url(first_course)).json()["items"]
        second_members = client.get(member_url(second_course)).json()["items"]
    assert account.username not in {member["username"] for member in first_members}
    assert account.username in {member["username"] for member in second_members}
    with pytest.raises(courses.PermissionDenied):
        permissions.require_course_permission(engine, account, first_course, allowed_action)
    assert permissions.require_course_permission(
        engine, account, second_course, allowed_action,
    ) is role


def test_all_member_endpoints_require_teacher_membership(member_api):
    engine = member_api
    teacher = create_account(engine, "teacher-owner", can_create_course=True)
    course_id = create_course(engine, teacher)
    student = add_member(engine, course_id, teacher, CourseRole.STUDENT, "student-blocked")
    assistant = add_member(engine, course_id, teacher, CourseRole.TA, "assistant-blocked")
    other_teacher = create_account(engine, "teacher-other", can_create_course=True)
    create_course(engine, other_teacher)
    target = create_account(engine, "fixture-target")
    before = member_count(engine, course_id)

    with TestClient(app, base_url=ORIGIN) as anonymous:
        for response in call_all_member_endpoints(anonymous, course_id, target.id):
            assert_error(response, 401, "AUTH_REQUIRED")
        for headers in ({}, {"Origin": "https://another.test"}):
            assert_error(
                anonymous.post(
                    member_url(course_id), headers=headers,
                    json={"user_id": str(target.id), "role": "student"},
                ),
                403, "ORIGIN_FORBIDDEN",
            )
            assert_error(
                anonymous.delete(f"{member_url(course_id)}/{target.id}", headers=headers),
                403, "ORIGIN_FORBIDDEN",
            )

    for actor in (student, assistant, other_teacher):
        with signed_in(engine, actor) as client:
            for response in call_all_member_endpoints(client, course_id, target.id):
                assert_error(response, 403, "FORBIDDEN")

    with signed_in(engine, teacher) as client:
        for response in call_all_member_endpoints(client, uuid4(), target.id):
            assert_error(response, 403, "FORBIDDEN")

    assert member_count(engine, course_id) == before


def test_member_writes_require_same_origin_and_do_not_change_data(member_api):
    engine = member_api
    teacher = create_account(engine, "teacher-origin", can_create_course=True)
    course_id = create_course(engine, teacher)
    target = create_account(engine, "target-origin")
    existing = add_member(engine, course_id, teacher, CourseRole.STUDENT, "existing-origin")
    before = member_count(engine, course_id)

    with signed_in(engine, teacher) as client:
        for origin in (None, "http://127.0.0.1:5174", "https://another.test", "null"):
            headers = {} if origin is None else {"Origin": origin}
            post = client.post(
                member_url(course_id), headers=headers,
                json={"user_id": str(target.id), "role": "student"},
            )
            delete = client.delete(f"{member_url(course_id)}/{existing.id}", headers=headers)
            assert_error(post, 403, "ORIGIN_FORBIDDEN")
            assert_error(delete, 403, "ORIGIN_FORBIDDEN")

    assert member_count(engine, course_id) == before
    assert courses.resolve_course_role(engine, target.id, course_id) is None
    assert courses.resolve_course_role(engine, existing.id, course_id) is CourseRole.STUDENT


def test_grant_rejects_unknown_disabled_teacher_and_invalid_roles(member_api):
    engine = member_api
    teacher = create_account(engine, "teacher-grant-errors", can_create_course=True)
    course_id = create_course(engine, teacher)
    disabled = create_account(engine, "disabled-grant", active=False)
    before = member_count(engine, course_id)

    with signed_in(engine, teacher) as client:
        for user_id in (uuid4(), disabled.id):
            assert_error(
                client.post(
                    member_url(course_id), headers=WRITE_HEADERS,
                    json={"user_id": str(user_id), "role": "student"},
                ),
                404, "USER_NOT_FOUND",
            )

        for role in ("teacher", "admin"):
            assert_error(
                client.post(
                    member_url(course_id), headers=WRITE_HEADERS,
                    json={"user_id": str(uuid4()), "role": role},
                ),
                422, "INVALID_REQUEST",
            )

        assert_error(
            client.post(
                member_url(course_id), headers=WRITE_HEADERS,
                json={"user_id": "not-a-uuid", "role": "student"},
            ),
            422, "INVALID_REQUEST",
        )
        assert_error(
            client.post(
                member_url(course_id), headers=WRITE_HEADERS,
                json={"user_id": str(uuid4()), "role": "student", "extra": True},
            ),
            422, "INVALID_REQUEST",
        )
        assert_error(
            client.delete(f"{member_url(course_id)}/not-a-uuid", headers=WRITE_HEADERS),
            422, "INVALID_REQUEST",
        )
        assert_error(
            client.get("/api/courses/not-a-uuid/members"),
            422, "INVALID_REQUEST",
        )

    assert member_count(engine, course_id) == before


def test_revoke_rejects_non_member_and_teacher_role(member_api):
    engine = member_api
    teacher = create_account(engine, "teacher-revoke-errors", can_create_course=True)
    course_id = create_course(engine, teacher)
    outsider = create_account(engine, "outsider-revoke")
    before = member_count(engine, course_id)

    with signed_in(engine, teacher) as client:
        assert_error(
            client.delete(f"{member_url(course_id)}/{outsider.id}", headers=WRITE_HEADERS),
            404, "MEMBER_NOT_FOUND",
        )
        assert_error(
            client.post(
                member_url(course_id), headers=WRITE_HEADERS,
                json={"user_id": str(teacher.id), "role": "student"},
            ),
            409, "CANNOT_MODIFY_TEACHER_ROLE",
        )
        assert_error(
            client.delete(f"{member_url(course_id)}/{teacher.id}", headers=WRITE_HEADERS),
            409, "CANNOT_MODIFY_TEACHER_ROLE",
        )

    assert member_count(engine, course_id) == before
    assert courses.resolve_course_role(engine, teacher.id, course_id) is CourseRole.TEACHER


def test_auth_engine_unavailable_maps_to_course_unavailable(member_api, monkeypatch):
    engine = member_api
    teacher = create_account(engine, "teacher-auth-engine-down", can_create_course=True)
    course_id = create_course(engine, teacher)

    def unavailable():
        raise auth_routes._error(503, "AUTH_UNAVAILABLE")

    monkeypatch.setattr(auth_routes, "_auth_engine", unavailable)
    with TestClient(app, base_url=ORIGIN) as client:
        client.cookies.set(COOKIE, "fixture-token", path="/api")
        response = client.get(member_url(course_id))

    assert_error(response, 503, "COURSE_UNAVAILABLE")


def test_origin_check_precedes_auth_and_permission_for_writes(member_api):
    engine = member_api
    teacher = create_account(engine, "teacher-order", can_create_course=True)
    course_id = create_course(engine, teacher)
    student = add_member(engine, course_id, teacher, CourseRole.STUDENT, "student-order")
    target = create_account(engine, "target-order")
    payload = {"user_id": str(target.id), "role": "student"}

    with signed_in(engine, student) as client:
        assert_error(
            client.post(member_url(course_id), json=payload),
            403, "ORIGIN_FORBIDDEN",
        )
        assert_error(
            client.post(
                member_url(course_id), headers={"Origin": "https://another.test"}, json=payload,
            ),
            403, "ORIGIN_FORBIDDEN",
        )
        assert_error(
            client.post(member_url(course_id), headers=WRITE_HEADERS, json=payload),
            403, "FORBIDDEN",
        )


def test_engine_unavailable_returns_course_unavailable(member_api, monkeypatch):
    engine = member_api
    teacher = create_account(engine, "teacher-engine-down", can_create_course=True)
    course_id = create_course(engine, teacher)

    def unavailable():
        raise EngineUnavailable("数据库配置不可用")

    monkeypatch.setattr(course_member_routes, "get_engine", unavailable)
    with signed_in(engine, teacher) as client:
        response = client.get(member_url(course_id))

    assert_error(response, 503, "COURSE_UNAVAILABLE")


def test_database_failure_returns_course_unavailable_without_internal_details(member_api, monkeypatch):
    engine = member_api
    teacher = create_account(engine, "teacher-db-down", can_create_course=True)
    course_id = create_course(engine, teacher)

    def fail(*_args, **_kwargs):
        raise SQLAlchemyError("internal database details")

    monkeypatch.setattr(course_members, "list_course_members", fail)
    with signed_in(engine, teacher) as client:
        response = client.get(member_url(course_id))

    assert_error(response, 503, "COURSE_UNAVAILABLE")
    assert "internal database details" not in response.text
