"""#10 课程视频列表的查询、权限和排序。"""

from dataclasses import dataclass
from datetime import UTC, datetime
from secrets import token_urlsafe
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from app import auth, auth_routes, courses, models, permissions
from app.main import create_app
from tests.support import add_course

_ORIGIN = "http://127.0.0.1:5173"
_COOKIE_NAME = "fixture_video_list_session"
_UPLOADED_AT = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class CourseListFixture:
    client: TestClient
    teacher: auth.UserIdentity
    course_id: UUID
    other_course_id: UUID
    password: str


@pytest.fixture
def course_list(engine, monkeypatch):
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    monkeypatch.setenv("AUTH_COOKIE_NAME", _COOKIE_NAME)
    password = token_urlsafe(24)
    teacher = auth.create_account(engine, "fixture-list-teacher", password)
    permissions.grant_course_creation_permission(engine, teacher.id)
    course_id = add_course(engine, teacher)
    other_id = add_course(engine, teacher)
    with TestClient(create_app(), base_url=_ORIGIN) as client:
        yield CourseListFixture(client, teacher, course_id, other_id, password)


def _url(course_id):
    return f"/api/courses/{course_id}/videos"


def _sign_in(fixture, account):
    response = fixture.client.post(
        "/api/auth/login", headers={"Origin": _ORIGIN},
        json={"username": account.username, "password": fixture.password},
    )
    assert response.status_code == 200


def _add_video(engine, course_id, uploader_id, *, video_id=None, uploaded_at=_UPLOADED_AT, status="draft"):
    video_id = video_id or uuid4()
    filename = f"lecture-{video_id.hex[-6:]}.mp4"
    with engine.begin() as connection:
        connection.execute(
            models.videos.insert().values(
                video_id=video_id, course_id=course_id, uploaded_by=uploader_id,
                title=filename.removesuffix(".mp4"), original_filename=filename, uploaded_at=uploaded_at,
                video_status=status, size_bytes=1024, media_type="video/mp4", storage_key=f"{course_id}/{video_id}.mp4",
            )
        )
    return video_id


def test_teacher_lists_only_target_course_in_stable_order(engine, course_list):
    teacher = course_list.teacher
    course_id = course_list.course_id
    newer = datetime(2026, 1, 2, tzinfo=UTC)
    older_id = _add_video(engine, course_id, teacher.id, video_id=UUID(int=1), status="published")
    later_id = _add_video(engine, course_id, teacher.id, video_id=UUID(int=3), uploaded_at=newer)
    earlier_id = _add_video(
        engine, course_id, teacher.id, video_id=UUID(int=2), uploaded_at=newer, status="pending_review",
    )
    _add_video(engine, course_list.other_course_id, teacher.id, uploaded_at=newer)
    _sign_in(course_list, teacher)

    response = course_list.client.get(_url(course_id))

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    items = response.json()["items"]
    assert [item["video_id"] for item in items] == [str(earlier_id), str(later_id), str(older_id)]
    assert {item["course_id"] for item in items} == {str(course_id)}
    assert [item["video_status"] for item in items] == ["pending_review", "draft", "published"]
    assert items[0] == {
        "video_id": str(earlier_id), "course_id": str(course_id), "title": "lecture-000002",
        "original_filename": "lecture-000002.mp4", "uploaded_at": "2026-01-02T00:00:00Z",
        "video_status": "pending_review",
    }


def test_course_without_uploads_returns_empty_items(course_list):
    _sign_in(course_list, course_list.teacher)
    response = course_list.client.get(_url(course_list.course_id))

    assert response.status_code == 200
    assert response.json() == {"items": []}


def test_list_requires_a_login_session(course_list):
    response = course_list.client.get(_url(course_list.course_id))

    assert response.status_code == 401
    assert response.json() == {"detail": {"code": "AUTH_REQUIRED"}}


def test_student_and_unknown_course_return_forbidden(engine, course_list):
    student = auth.create_account(engine, "fixture-list-student", course_list.password)
    courses.grant_course_role(engine, course_list.course_id, student.id, courses.CourseRole.STUDENT, course_list.teacher.id)
    _sign_in(course_list, student)

    for course_id in (course_list.course_id, uuid4()):
        response = course_list.client.get(_url(course_id))
        assert response.status_code == 403
        assert response.json() == {"detail": {"code": "FORBIDDEN"}}


def test_ta_grant_and_revoke_take_effect_in_the_same_session(engine, course_list):
    teacher = course_list.teacher
    course_id = course_list.course_id
    other_course_id = course_list.other_course_id
    ta = auth.create_account(engine, "fixture-list-ta", course_list.password)
    first_video = _add_video(engine, course_id, teacher.id)
    other_video = _add_video(engine, other_course_id, teacher.id)
    courses.grant_course_role(engine, other_course_id, ta.id, courses.CourseRole.TA, teacher.id)
    _sign_in(course_list, ta)
    cookie = course_list.client.cookies.get(_COOKIE_NAME)

    assert course_list.client.get(_url(course_id)).status_code == 403
    courses.grant_course_role(engine, course_id, ta.id, courses.CourseRole.TA, teacher.id)
    allowed = course_list.client.get(_url(course_id))
    assert allowed.status_code == 200
    assert [item["video_id"] for item in allowed.json()["items"]] == [str(first_video)]
    assert allowed.json()["items"][0]["original_filename"].endswith(".mp4")
    assert allowed.json()["items"][0]["uploaded_at"] == "2026-01-01T00:00:00Z"

    courses.revoke_course_role(engine, course_id, ta.id)
    denied = course_list.client.get(_url(course_id))
    assert denied.status_code == 403
    assert denied.json() == {"detail": {"code": "FORBIDDEN"}}
    other = course_list.client.get(_url(other_course_id))
    assert other.status_code == 200
    assert [item["video_id"] for item in other.json()["items"]] == [str(other_video)]
    assert cookie is not None and course_list.client.cookies.get(_COOKIE_NAME) == cookie


def test_list_rejects_an_invalid_course_id(course_list):
    _sign_in(course_list, course_list.teacher)
    response = course_list.client.get(_url("not-a-uuid"))

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "INVALID_REQUEST"}}


def test_list_reports_database_unavailability(engine, course_list):
    _sign_in(course_list, course_list.teacher)

    @sa.event.listens_for(engine, "before_cursor_execute")
    def fail_video_query(connection, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT videos."):
            raise SQLAlchemyError("fixture listing failure")

    response = course_list.client.get(_url(course_list.course_id))

    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "VIDEO_SERVICE_UNAVAILABLE"}}


def test_runtime_openapi_exposes_the_video_list(course_list):
    schema = course_list.client.get("/openapi.json").json()
    operation = schema["paths"]["/api/courses/{course_id}/videos"]["get"]

    assert operation["operationId"] == "listUploadedCourseVideos"
    assert operation["security"] == [{"SessionCookie": []}]
    assert set(operation["responses"]) == {"200", "401", "403", "422", "503"}
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/VideoListResponse",
    }
