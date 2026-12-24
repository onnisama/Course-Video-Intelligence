"""学生已发布列表与受控播放的接口回归。"""

from dataclasses import dataclass
from pathlib import Path
from secrets import token_urlsafe
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest

from app import auth, auth_routes, course_member_routes, courses, models, permissions
from app.main import create_app
from tests.support import add_course, add_video

_ORIGIN = "http://127.0.0.1:5173"
_COOKIE_NAME = "fixture_student_video_session"
_MEDIA_BYTES = b"0123456789"


@dataclass(frozen=True)
class StudentVideoFixture:
    client: TestClient
    teacher: auth.UserIdentity
    student: auth.UserIdentity
    course_id: UUID
    other_course_id: UUID
    password: str
    storage_dir: Path


@pytest.fixture
def student_videos(engine, monkeypatch, tmp_path):
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    monkeypatch.setattr(course_member_routes, "get_engine", lambda: engine)
    monkeypatch.setenv("AUTH_COOKIE_NAME", _COOKIE_NAME)
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    password = token_urlsafe(24)
    teacher = auth.create_account(engine, "fixture-student-video-teacher", password)
    student = auth.create_account(engine, "fixture-student-video-student", password)
    permissions.grant_course_creation_permission(engine, teacher.id)
    course_id = add_course(engine, teacher)
    other_course_id = add_course(engine, teacher)
    courses.grant_course_role(engine, course_id, student.id, courses.CourseRole.STUDENT, teacher.id)
    with TestClient(create_app(), base_url=_ORIGIN) as client:
        yield StudentVideoFixture(client, teacher, student, course_id, other_course_id, password, tmp_path)


def _sign_in(client, identity, password):
    response = client.post(
        "/api/auth/login", headers={"Origin": _ORIGIN}, json={"username": identity.username, "password": password},
    )
    assert response.status_code == 200


def _list_url(course_id):
    return f"/api/courses/{course_id}/published-videos"


def _play_url(course_id, video_id):
    return f"/api/courses/{course_id}/videos/{video_id}/playback"


def _add_playable_video(engine, fixture, course_id):
    video_id = add_video(engine, course_id, fixture.teacher.id, status="published", size_bytes=len(_MEDIA_BYTES))
    file_path = fixture.storage_dir / str(course_id) / f"{video_id}.mp4"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(_MEDIA_BYTES)
    return video_id


def _assert_error(response, status, code):
    assert response.status_code == status
    assert response.json() == {"detail": {"code": code}}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("duration", [None, 12.125])
def test_student_lists_only_published_videos_in_target_course(engine, student_videos, duration):
    fixture = student_videos
    course_id = fixture.course_id
    published_id = add_video(engine, course_id, fixture.teacher.id, status="published", video_id=UUID(int=1))
    if duration is not None:
        with engine.begin() as db:
            db.execute(models.videos.update().where(models.videos.c.video_id == published_id).values(
                duration_seconds=duration,
            ))
    add_video(engine, course_id, fixture.teacher.id, status="draft")
    add_video(engine, course_id, fixture.teacher.id, status="pending_review")
    add_video(engine, fixture.other_course_id, fixture.teacher.id, status="published")
    _sign_in(fixture.client, fixture.student, fixture.password)

    response = fixture.client.get(_list_url(course_id))

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"items": [{
        "video_id": str(published_id),
        "title": "lecture-000001",
        "video_status": "published",
        "duration_seconds": duration,
    }]}


def test_course_with_only_drafts_returns_empty_published_list(engine, student_videos):
    fixture = student_videos
    add_video(engine, fixture.course_id, fixture.teacher.id)
    _sign_in(fixture.client, fixture.student, fixture.password)

    response = fixture.client.get(_list_url(fixture.course_id))

    assert response.status_code == 200
    assert response.json() == {"items": []}


def test_both_student_routes_require_login(student_videos):
    fixture = student_videos
    response = fixture.client.get(_list_url(fixture.course_id))
    _assert_error(response, 401, "AUTH_REQUIRED")
    response = fixture.client.get(_play_url(fixture.course_id, uuid4()), headers={"Range": "bytes=0-3"})
    _assert_error(response, 401, "AUTH_REQUIRED")
    assert "content-range" not in response.headers


def test_non_student_cannot_use_student_video_routes(engine, student_videos):
    fixture = student_videos
    teacher = fixture.teacher
    assistant = auth.create_account(engine, "fixture-student-video-ta", fixture.password)
    courses.grant_course_role(engine, fixture.course_id, assistant.id, courses.CourseRole.TA, teacher.id)
    video_id = _add_playable_video(engine, fixture, fixture.course_id)
    for actor in (teacher, assistant):
        _sign_in(fixture.client, actor, fixture.password)
        _assert_error(fixture.client.get(_list_url(fixture.course_id)), 403, "FORBIDDEN")
        _assert_error(fixture.client.get(_play_url(fixture.course_id, video_id)), 403, "FORBIDDEN")


def test_playback_checks_course_membership_and_video_course_separately(engine, student_videos):
    fixture = student_videos
    other_id = _add_playable_video(engine, fixture, fixture.other_course_id)
    _sign_in(fixture.client, fixture.student, fixture.password)

    _assert_error(fixture.client.get(_list_url(fixture.other_course_id)), 403, "FORBIDDEN")
    response = fixture.client.get(_play_url(fixture.other_course_id, other_id), headers={"Range": "bytes=99-"})
    _assert_error(response, 403, "FORBIDDEN")
    assert "content-range" not in response.headers
    _assert_error(fixture.client.get(_play_url(fixture.course_id, other_id)), 404, "VIDEO_NOT_FOUND")


@pytest.mark.parametrize("status", ["draft", "pending_review"])
def test_student_cannot_play_an_unpublished_video(engine, student_videos, status):
    fixture = student_videos
    video_id = add_video(engine, fixture.course_id, fixture.teacher.id, status=status)
    _sign_in(fixture.client, fixture.student, fixture.password)

    response = fixture.client.get(_play_url(fixture.course_id, video_id), headers={"Range": "bytes=0-3"})

    _assert_error(response, 404, "VIDEO_NOT_FOUND")


@pytest.mark.parametrize(
    ("request_headers", "status", "content", "content_range"),
    [
        ({}, 200, _MEDIA_BYTES, None),
        ({"Range": "bytes=0-3"}, 206, b"0123", "bytes 0-3/10"),
        ({"Range": "bytes=4-"}, 206, b"456789", "bytes 4-9/10"),
        ({"Range": "bytes=-3"}, 206, b"789", "bytes 7-9/10"),
        ({"Range": "bytes=8-20"}, 206, b"89", "bytes 8-9/10"),
        ({"Range": "bytes=-20"}, 206, _MEDIA_BYTES, "bytes 0-9/10"),
        ({"Range": "bytes=4-2"}, 200, _MEDIA_BYTES, None),
        ({"Range": "items=0-3"}, 200, _MEDIA_BYTES, None),
        ({"Range": "bytes=0-1,4-5"}, 200, _MEDIA_BYTES, None),
        ({"Range": "bytes=0-3", "If-Range": '"stale"'}, 200, _MEDIA_BYTES, None),
    ],
    ids=["full", "bounded", "open-ended", "suffix", "clamped", "long-suffix",
         "invalid", "unknown-unit", "multiple", "if-range"],
)
def test_playback_returns_requested_media_bytes(engine, student_videos, request_headers, status, content, content_range):
    fixture = student_videos
    video_id = _add_playable_video(engine, fixture, fixture.course_id)
    _sign_in(fixture.client, fixture.student, fixture.password)

    response = fixture.client.get(_play_url(fixture.course_id, video_id), headers=request_headers)

    assert response.status_code == status
    assert response.headers["content-type"] == "video/mp4"
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-length"] == str(len(content))
    assert response.headers.get("content-range") == content_range
    assert response.content == content


@pytest.mark.parametrize("range_header", ["bytes=10-", "bytes=-0"])
def test_unsatisfiable_range_reports_complete_file_size(engine, student_videos, range_header):
    fixture = student_videos
    video_id = _add_playable_video(engine, fixture, fixture.course_id)
    _sign_in(fixture.client, fixture.student, fixture.password)

    response = fixture.client.get(_play_url(fixture.course_id, video_id), headers={"Range": range_header})

    _assert_error(response, 416, "RANGE_NOT_SATISFIABLE")
    assert response.headers["content-range"] == "bytes */10"


def test_authorized_playback_reports_unavailable_storage(engine, student_videos):
    fixture = student_videos
    video_id = add_video(engine, fixture.course_id, fixture.teacher.id, status="published")
    _sign_in(fixture.client, fixture.student, fixture.password)

    response = fixture.client.get(_play_url(fixture.course_id, video_id), headers={"Range": "bytes=0-3"})

    _assert_error(response, 503, "VIDEO_SERVICE_UNAVAILABLE")


def test_invalid_uuid_during_student_video_requests_returns_422(student_videos):
    fixture = student_videos
    _sign_in(fixture.client, fixture.student, fixture.password)

    _assert_error(fixture.client.get(_list_url("invalid")), 422, "INVALID_REQUEST")
    _assert_error(fixture.client.get(_play_url(fixture.course_id, "invalid")), 422, "INVALID_REQUEST")


def test_course_revoke_stops_list_and_new_range_requests_in_same_session(engine, student_videos):
    fixture = student_videos
    course_id = fixture.course_id
    other_course_id = fixture.other_course_id
    video_id = _add_playable_video(engine, fixture, course_id)
    other_video_id = _add_playable_video(engine, fixture, other_course_id)
    courses.grant_course_role(engine, other_course_id, fixture.student.id, courses.CourseRole.STUDENT, fixture.teacher.id)
    _sign_in(fixture.client, fixture.student, fixture.password)
    cookie = fixture.client.cookies.get(_COOKIE_NAME)
    media_range = {"Range": "bytes=0-3"}

    assert fixture.client.get(_list_url(course_id)).status_code == 200
    assert fixture.client.get(_play_url(course_id, video_id), headers=media_range).status_code == 206
    with TestClient(create_app(), base_url=_ORIGIN) as teacher_client:
        _sign_in(teacher_client, fixture.teacher, fixture.password)
        revoked = teacher_client.delete(
            f"/api/courses/{course_id}/members/{fixture.student.id}", headers={"Origin": _ORIGIN},
        )
    assert revoked.status_code == 204

    _assert_error(fixture.client.get(_list_url(course_id)), 403, "FORBIDDEN")
    _assert_error(fixture.client.get(_play_url(course_id, video_id), headers=media_range), 403, "FORBIDDEN")
    assert fixture.client.get(_play_url(other_course_id, other_video_id), headers=media_range).status_code == 206
    assert cookie is not None and fixture.client.cookies.get(_COOKIE_NAME) == cookie


def test_runtime_openapi_reports_the_student_routes_and_byte_responses(student_videos):
    schema = student_videos.client.get("/openapi.json").json()
    listing = schema["paths"]["/api/courses/{course_id}/published-videos"]["get"]
    playback = schema["paths"]["/api/courses/{course_id}/videos/{video_id}/playback"]["get"]

    assert listing["operationId"] == "listPublishedCourseVideos"
    assert playback["operationId"] == "playPublishedCourseVideo"
    assert listing["security"] == playback["security"] == [{"SessionCookie": []}]
    assert set(listing["responses"]) == {"200", "401", "403", "422", "503"}
    assert set(playback["responses"]) == {"200", "206", "401", "403", "404", "416", "422", "503"}
    for status in ("200", "206"):
        assert set(playback["responses"][status]["content"]) == {"video/mp4"}
    for status in ("206", "416"):
        assert "Content-Range" in playback["responses"][status]["headers"]
