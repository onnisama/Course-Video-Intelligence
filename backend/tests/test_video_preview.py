"""#87 审核预览与学生播放的权限、状态及分段请求回归。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest

from app import auth, auth_routes, course_member_routes, courses, models, permissions, videos
from app.main import create_app
from tests.support import add_course, add_video

_ORIGIN = "http://127.0.0.1:5173"
_COOKIE = "fixture_review_session"
_MEDIA = b"0123456789"
_RANGE = {"Range": "bytes=2-5"}


@dataclass(frozen=True)
class ReviewCourse:
    course_id: UUID
    teacher: auth.UserIdentity
    assistant: auth.UserIdentity
    password: str


@pytest.fixture
def review(engine):
    password = token_urlsafe(24)
    teacher = auth.create_account(engine, "preview-teacher", password)
    assistant = auth.create_account(engine, "preview-assistant", password)
    permissions.grant_course_creation_permission(engine, teacher.id)
    course_id = add_course(engine, teacher)
    courses.grant_course_role(engine, course_id, assistant.id, courses.CourseRole.TA, teacher.id)
    return ReviewCourse(course_id, teacher, assistant, password)


@pytest.fixture
def client(engine, monkeypatch, tmp_path):
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    monkeypatch.setattr(course_member_routes, "get_engine", lambda: engine)
    monkeypatch.setenv("AUTH_COOKIE_NAME", _COOKIE)
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    with TestClient(create_app(), base_url=_ORIGIN) as http:
        yield http


def _login(client, actor, password):
    response = client.post(
        "/api/auth/login", headers={"Origin": _ORIGIN}, json={"username": actor.username, "password": password},
    )
    assert response.status_code == 200


def _video(engine, tmp_path, review, status="pending_review"):
    video_id = add_video(engine, review.course_id, review.teacher.id, status=status, size_bytes=len(_MEDIA))
    path = tmp_path / str(review.course_id) / f"{video_id}.mp4"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(_MEDIA)
    return video_id


def _url(course_id, video_id):
    return f"/api/courses/{course_id}/videos/{video_id}/preview"


def _error(response, status, code):
    assert response.status_code == status
    assert response.json() == {"detail": {"code": code}}
    assert response.headers["cache-control"] == "no-store"
    if status != 416:
        assert "content-range" not in response.headers


@pytest.mark.parametrize("status", ["pending_review", "published"])
@pytest.mark.parametrize("role", ["teacher", "ta"])
def test_preview_streams_original_without_changing_video(engine, tmp_path, review, client, status, role):
    video_id = _video(engine, tmp_path, review, status)
    before = videos.list_uploaded_videos(engine, review.course_id)
    _login(client, review.teacher if role == "teacher" else review.assistant, review.password)
    url = _url(review.course_id, video_id)

    full = client.get(url)
    assert full.status_code == 200
    assert full.content == _MEDIA
    assert "content-range" not in full.headers
    partial = client.get(url, headers=_RANGE)
    assert partial.status_code == 206
    assert partial.content == _MEDIA[2:6]
    assert partial.headers["content-range"] == "bytes 2-5/10"
    for response in (full, partial):
        assert response.headers["content-type"] == "video/mp4"
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["accept-ranges"] == "bytes"
        assert response.headers["content-length"] == str(len(response.content))
    assert videos.list_uploaded_videos(engine, review.course_id) == before


def test_preview_rechecks_session_on_next_range(engine, tmp_path, review, client):
    url = _url(review.course_id, _video(engine, tmp_path, review))
    _error(client.get(url), 401, "AUTH_REQUIRED")
    _login(client, review.assistant, review.password)
    assert client.get(url, headers=_RANGE).status_code == 206
    with engine.begin() as connection:
        connection.execute(models.login_sessions.update().values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    _error(client.get(url, headers=_RANGE), 401, "AUTH_REQUIRED")


def test_preview_checks_role_in_target_course_before_video_or_range(engine, tmp_path, review, client):
    other_course = add_course(engine, review.teacher)
    other_id = add_video(engine, other_course, review.teacher.id, status="published")
    video_id = _video(engine, tmp_path, review, "draft")
    _login(client, review.assistant, review.password)
    for hidden_id in (other_id, video_id, uuid4()):
        _error(client.get(_url(review.course_id, hidden_id), headers=_RANGE), 404, "VIDEO_NOT_FOUND")
    # 同一账号在另一门课没有权限，不能通过越界请求获知文件大小。
    _error(client.get(_url(other_course, other_id), headers={"Range": "bytes=99-"}), 403, "FORBIDDEN")
    _error(client.get(_url(uuid4(), video_id)), 403, "FORBIDDEN")


@pytest.mark.parametrize("change", ["revoke", "demote"])
def test_role_change_blocks_next_preview_in_same_session(engine, tmp_path, review, client, change):
    video_id = _video(engine, tmp_path, review, "published")
    url = _url(review.course_id, video_id)
    _login(client, review.assistant, review.password)
    cookie = client.cookies.get(_COOKIE)
    assert client.get(url, headers=_RANGE).status_code == 206

    if change == "revoke":
        with TestClient(create_app(), base_url=_ORIGIN) as teacher:
            _login(teacher, review.teacher, review.password)
            result = teacher.delete(
                f"/api/courses/{review.course_id}/members/{review.assistant.id}", headers={"Origin": _ORIGIN},
            )
            assert result.status_code == 204
    else:
        courses.grant_course_role(
            engine, review.course_id, review.assistant.id, courses.CourseRole.STUDENT, review.teacher.id,
        )
        playback = f"/api/courses/{review.course_id}/videos/{video_id}/playback"
        assert client.get(playback, headers=_RANGE).status_code == 206

    _error(client.get(url), 403, "FORBIDDEN")
    _error(client.get(url, headers={"Range": "bytes=6-"}), 403, "FORBIDDEN")
    assert cookie is not None and client.cookies.get(_COOKIE) == cookie


def test_re_review_stops_only_student_playback_until_republished(engine, tmp_path, review, client):
    video_id = _video(engine, tmp_path, review, "published")
    student = auth.create_account(engine, "preview-student", review.password)
    courses.grant_course_role(engine, review.course_id, student.id, courses.CourseRole.STUDENT, review.teacher.id)
    _login(client, student, review.password)
    preview = _url(review.course_id, video_id)
    playback = f"/api/courses/{review.course_id}/videos/{video_id}/playback"
    listing = f"/api/courses/{review.course_id}/published-videos"
    with TestClient(create_app(), base_url=_ORIGIN) as reviewer:
        _login(reviewer, review.assistant, review.password)
        # 直接设置审核模块的输出状态，两端沿用原会话与原地址。
        for status in ("published", "pending_review", "published"):
            with engine.begin() as connection:
                connection.execute(
                    models.videos.update().where(models.videos.c.video_id == video_id).values(video_status=status)
                )
            assert reviewer.get(preview, headers=_RANGE).status_code == 206
            _error(client.get(preview, headers=_RANGE), 403, "FORBIDDEN")
            response = client.get(playback, headers=_RANGE)
            items = client.get(listing).json()["items"]
            if status == "pending_review":
                _error(response, 404, "VIDEO_NOT_FOUND")
                assert items == []
            else:
                assert response.status_code == 206
                assert [item["video_id"] for item in items] == [str(video_id)]


def test_preview_validates_ids_storage_and_range(engine, tmp_path, review, client):
    _login(client, review.teacher, review.password)
    video_id = _video(engine, tmp_path, review)
    _error(client.get(_url("invalid", video_id)), 422, "INVALID_REQUEST")
    _error(client.get(_url(review.course_id, "invalid")), 422, "INVALID_REQUEST")
    url = _url(review.course_id, video_id)
    beyond = client.get(url, headers={"Range": "bytes=10-"})
    _error(beyond, 416, "RANGE_NOT_SATISFIABLE")
    assert beyond.headers["content-range"] == "bytes */10"

    missing = add_video(engine, review.course_id, review.teacher.id, status="pending_review")
    _error(client.get(_url(review.course_id, missing), headers=_RANGE), 503, "VIDEO_SERVICE_UNAVAILABLE")


def test_preview_openapi_documents_session_range_and_responses(client):
    route = "/api/courses/{course_id}/videos/{video_id}/preview"
    operation = client.get("/openapi.json").json()["paths"][route]["get"]
    assert operation["operationId"] == "previewCourseVideo"
    assert operation["security"] == [{"SessionCookie": []}]
    assert any(p["name"] == "Range" and p["in"] == "header" for p in operation["parameters"])
    responses = operation["responses"]
    assert set(responses) == {"200", "206", "401", "403", "404", "416", "422", "503"}
    for status in ("200", "206"):
        assert set(responses[status]["content"]) == {"video/mp4"}
        assert {"Cache-Control", "Accept-Ranges", "Content-Length"} <= responses[status]["headers"].keys()
    for status in ("206", "416"):
        assert "Content-Range" in responses[status]["headers"]
