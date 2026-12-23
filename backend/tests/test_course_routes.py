"""课程创建、编辑、列表和详情接口的测试。"""

from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app import auth, auth_routes, course_member_routes, course_routes, courses, models
from app.courses import CourseRole
from app.engine import EngineUnavailable
from app.main import create_app
from tests.support import add_course, add_member, add_user

ORIGIN = "http://127.0.0.1:5173"
COOKIE = auth_routes.get_auth_cookie_name()


@pytest.fixture
def client(engine, monkeypatch):
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    monkeypatch.setattr(course_routes, "_course_engine", lambda: engine)
    with TestClient(create_app(), base_url=ORIGIN) as client:
        yield client


def issue_session(engine, user_id):
    """直接写入登录会话，避免在课程接口测试里重复覆盖登录流程。"""
    token = token_urlsafe(32)
    with engine.begin() as connection:
        connection.execute(
            models.login_sessions.insert().values(
                id=uuid4(), user_id=user_id, token_digest=auth._token_digest(token),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
    return token


def sign_in(client, engine, identity):
    client.cookies.set(COOKIE, issue_session(engine, identity.id))


def test_create_course_returns_record_and_teacher_membership_without_readback(client, engine, monkeypatch):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    sign_in(client, engine, teacher)

    def fail_readback(*_args):
        raise sa.exc.SQLAlchemyError("额外读取失败")

    monkeypatch.setattr(courses, "get_course", fail_readback)
    response = client.post("/api/courses", headers={"Origin": ORIGIN}, json={"title": "  数据结构  "})

    assert response.status_code == 201
    body = response.json()
    assert body["title"] == "数据结构"
    assert UUID(body["id"])
    assert response.headers["cache-control"] == "no-store"
    with engine.connect() as connection:
        role = connection.execute(
            sa.select(models.course_members.c.role).where(models.course_members.c.course_id == UUID(body["id"]))
        ).scalar_one()
    assert role == CourseRole.TEACHER.value


def test_create_course_rolls_back_when_teacher_membership_insert_fails(client, engine):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    sign_in(client, engine, teacher)

    @sa.event.listens_for(engine, "before_execute")
    def fail_membership_insert(_conn, statement, _multiparams, _params, _options):
        if isinstance(statement, sa.sql.Insert) and statement.table is models.course_members:
            raise sa.exc.SQLAlchemyError("教师成员写入失败")

    response = client.post("/api/courses", headers={"Origin": ORIGIN}, json={"title": "应回滚的课程"})

    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "COURSE_UNAVAILABLE"}}
    with engine.connect() as connection:
        assert connection.execute(sa.select(models.courses)).all() == []
        assert connection.execute(sa.select(models.course_members)).all() == []


def test_course_route_reports_auth_engine_unavailable(monkeypatch):
    def unavailable_engine():
        raise EngineUnavailable("测试认证引擎不可用")

    auth_routes._auth_engine.cache_clear()
    monkeypatch.setattr(auth_routes, "get_engine", unavailable_engine)
    with TestClient(create_app(), base_url=ORIGIN) as client:
        client.cookies.set(COOKIE, "test-session-token")
        response = client.get("/api/courses")

    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "AUTH_UNAVAILABLE"}}
    assert response.headers["cache-control"] == "no-store"


def test_create_course_requires_granted_permission(client, engine):
    account = add_user(engine, "teacher-b")
    sign_in(client, engine, account)

    response = client.post("/api/courses", headers={"Origin": ORIGIN}, json={"title": "不应创建的课程"})

    assert response.status_code == 403
    assert response.json() == {"detail": {"code": "FORBIDDEN"}}
    with engine.connect() as connection:
        assert connection.execute(sa.select(sa.func.count()).select_from(models.courses)).scalar_one() == 0


def test_create_course_requires_session(client):
    response = client.post("/api/courses", headers={"Origin": ORIGIN}, json={"title": "未登录课程"})

    assert response.status_code == 401
    assert response.json() == {"detail": {"code": "AUTH_REQUIRED"}}


def test_create_course_requires_same_origin(client, engine):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    sign_in(client, engine, teacher)

    response = client.post(
        "/api/courses", headers={"Origin": "http://127.0.0.1:5174"}, json={"title": "跨源课程"},
    )

    assert response.status_code == 403
    assert response.json() == {"detail": {"code": "ORIGIN_FORBIDDEN"}}


@pytest.mark.parametrize("title", ["", "   ", "长" * 201, "A\x00B", "\x00", " \x00 "])
def test_create_course_rejects_invalid_title(client, engine, title):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    sign_in(client, engine, teacher)

    response = client.post("/api/courses", headers={"Origin": ORIGIN}, json={"title": title})

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "INVALID_REQUEST"}}
    with engine.connect() as connection:
        assert connection.execute(sa.select(sa.func.count()).select_from(models.courses)).scalar_one() == 0


def test_list_courses_returns_only_own_memberships(client, engine):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    other_teacher = add_user(engine, "teacher-b", can_create_course=True)
    own_course = add_course(engine, teacher)
    add_course(engine, other_teacher)
    student = add_user(engine, "student-a")
    student_course = add_course(engine, other_teacher)
    courses.grant_course_role(engine, student_course, student.id, CourseRole.STUDENT, other_teacher.id)

    sign_in(client, engine, teacher)
    response = client.get("/api/courses")

    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["id"] for item in items] == [str(own_course)]
    assert items[0]["role"] == CourseRole.TEACHER.value

    sign_in(client, engine, student)
    student_items = client.get("/api/courses").json()["items"]
    assert [(item["id"], item["role"]) for item in student_items] == [(str(student_course), CourseRole.STUDENT.value)]


def test_list_courses_returns_empty_list_without_memberships(client, engine):
    account = add_user(engine, "outsider")
    sign_in(client, engine, account)

    response = client.get("/api/courses")

    assert response.status_code == 200
    assert response.json() == {"items": []}


@pytest.mark.parametrize("role", [CourseRole.STUDENT, CourseRole.TA], ids=["student", "ta"])
def test_course_access_reflects_membership_revocation_without_relogin(client, engine, monkeypatch, role):
    monkeypatch.setattr(course_member_routes, "_course_member_engine", lambda: engine)
    teacher = add_user(engine, "teacher-revoke", can_create_course=True)
    revoked_course = add_course(engine, teacher)
    retained_course = add_course(engine, teacher)
    member = add_member(engine, revoked_course, role, teacher)
    courses.grant_course_role(engine, retained_course, member.id, role, teacher.id)
    sign_in(client, engine, member)

    before = client.get("/api/courses")
    assert before.status_code == 200
    before_items = {item["id"]: item for item in before.json()["items"]}
    assert {course_id: item["role"] for course_id, item in before_items.items()} == {
        str(revoked_course): role.value,
        str(retained_course): role.value,
    }
    detail_before = client.get(f"/api/courses/{revoked_course}")
    assert detail_before.status_code == 200
    assert detail_before.json() == before_items[str(revoked_course)]

    with TestClient(client.app, base_url=ORIGIN) as teacher_client:
        sign_in(teacher_client, engine, teacher)
        revoked = teacher_client.delete(
            f"/api/courses/{revoked_course}/members/{member.id}", headers={"Origin": ORIGIN},
        )
    assert revoked.status_code == 204

    after = client.get("/api/courses")
    assert after.status_code == 200
    assert after.json() == {"items": [before_items[str(retained_course)]]}
    denied = client.get(f"/api/courses/{revoked_course}")
    assert denied.status_code == 403
    assert denied.json() == {"detail": {"code": "FORBIDDEN"}}
    assert denied.headers["cache-control"] == "no-store"

    retained = client.get(f"/api/courses/{retained_course}")
    assert retained.status_code == 200
    assert retained.json() == before_items[str(retained_course)]
    identity = client.get("/api/auth/me")
    assert identity.status_code == 200
    assert identity.json() == member.model_dump(mode="json")


def test_list_courses_requires_session(client):
    response = client.get("/api/courses")

    assert response.status_code == 401
    assert response.json() == {"detail": {"code": "AUTH_REQUIRED"}}


@pytest.mark.parametrize("role", list(CourseRole))
def test_read_course_returns_only_authorized_course_details(client, engine, role):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    other_teacher = add_user(engine, "teacher-b", can_create_course=True)
    own_course = add_course(engine, teacher)
    other_course = add_course(engine, other_teacher)
    member = teacher if role == CourseRole.TEACHER else add_member(engine, own_course, role, teacher)
    sign_in(client, engine, member)

    response = client.get(f"/api/courses/{own_course}")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    record = courses.get_course(engine, own_course)
    detail = response.json()
    assert detail["id"] == str(own_course)
    assert detail["title"] == record.title
    assert detail["role"] == role.value
    assert datetime.fromisoformat(detail["created_at"]) == record.created_at
    assert datetime.fromisoformat(detail["updated_at"]) == record.updated_at
    for unavailable_course in (other_course, uuid4()):
        denied = client.get(f"/api/courses/{unavailable_course}")
        assert denied.status_code == 403
        assert denied.json() == {"detail": {"code": "FORBIDDEN"}}
        assert denied.headers["cache-control"] == "no-store"


def test_read_course_requires_session(client, engine):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    course_id = add_course(engine, teacher)

    response = client.get(f"/api/courses/{course_id}")

    assert response.status_code == 401
    assert response.json() == {"detail": {"code": "AUTH_REQUIRED"}}


def test_read_course_rejects_invalid_course_id(client, engine):
    account = add_user(engine, "member-a")
    sign_in(client, engine, account)

    response = client.get("/api/courses/not-a-uuid")

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "INVALID_REQUEST"}}


def test_read_course_does_not_expose_database_errors(client, engine, monkeypatch):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    course_id = add_course(engine, teacher)
    sign_in(client, engine, teacher)

    def unavailable_course(*_args):
        raise sa.exc.SQLAlchemyError("合成数据库故障")

    monkeypatch.setattr(courses, "get_course_for_user", unavailable_course)
    response = client.get(f"/api/courses/{course_id}")

    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "COURSE_UNAVAILABLE"}}
    assert response.headers["cache-control"] == "no-store"


def test_update_course_renames_for_teacher(client, engine):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    course_id = add_course(engine, teacher)
    sign_in(client, engine, teacher)

    response = client.patch(
        f"/api/courses/{course_id}", headers={"Origin": ORIGIN}, json={"title": "  新课程名称  "},
    )

    assert response.status_code == 200
    assert response.json()["title"] == "新课程名称"
    assert response.json()["id"] == str(course_id)
    with engine.connect() as connection:
        title = connection.execute(
            sa.select(models.courses.c.title).where(models.courses.c.id == course_id)
        ).scalar_one()
    assert title == "新课程名称"


@pytest.mark.parametrize("role", [CourseRole.TA, CourseRole.STUDENT])
def test_update_course_rejects_members_without_edit_permission(client, engine, role):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    course_id = add_course(engine, teacher)
    member = add_user(engine, f"member-{uuid4().hex[:8]}")
    courses.grant_course_role(engine, course_id, member.id, role, teacher.id)
    sign_in(client, engine, member)

    response = client.patch(f"/api/courses/{course_id}", headers={"Origin": ORIGIN}, json={"title": "越权改名"})

    assert response.status_code == 403
    assert response.json() == {"detail": {"code": "FORBIDDEN"}}
    with engine.connect() as connection:
        title = connection.execute(
            sa.select(models.courses.c.title).where(models.courses.c.id == course_id)
        ).scalar_one()
    assert title != "越权改名"


def test_update_course_rejects_teacher_of_another_course(client, engine):
    owner = add_user(engine, "teacher-a", can_create_course=True)
    other = add_user(engine, "teacher-b", can_create_course=True)
    course_id = add_course(engine, owner)
    add_course(engine, other)
    sign_in(client, engine, other)

    response = client.patch(f"/api/courses/{course_id}", headers={"Origin": ORIGIN}, json={"title": "越权改名"})

    assert response.status_code == 403
    assert response.json() == {"detail": {"code": "FORBIDDEN"}}


@pytest.mark.parametrize("title", ["", "   ", "长" * 201, "A\x00B", "\x00", " \x00 "])
def test_update_course_rejects_invalid_title(client, engine, title):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    course_id = add_course(engine, teacher)
    original_title = courses.get_course(engine, course_id).title
    sign_in(client, engine, teacher)

    response = client.patch(f"/api/courses/{course_id}", headers={"Origin": ORIGIN}, json={"title": title})

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "INVALID_REQUEST"}}
    assert courses.get_course(engine, course_id).title == original_title


def test_update_course_rejects_invalid_course_id(client, engine):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    sign_in(client, engine, teacher)

    response = client.patch("/api/courses/not-a-uuid", headers={"Origin": ORIGIN}, json={"title": "课程"})

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "INVALID_REQUEST"}}


def test_update_course_requires_same_origin(client, engine):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    course_id = add_course(engine, teacher)
    sign_in(client, engine, teacher)

    response = client.patch(
        f"/api/courses/{course_id}", headers={"Origin": "https://another.test"}, json={"title": "跨源改名"},
    )

    assert response.status_code == 403
    assert response.json() == {"detail": {"code": "ORIGIN_FORBIDDEN"}}


def test_update_course_requires_session(client, engine):
    teacher = add_user(engine, "teacher-a", can_create_course=True)
    course_id = add_course(engine, teacher)

    response = client.patch(f"/api/courses/{course_id}", headers={"Origin": ORIGIN}, json={"title": "未登录改名"})

    assert response.status_code == 401
    assert response.json() == {"detail": {"code": "AUTH_REQUIRED"}}
