"""#9 上传接口的课程权限、文件保存与入库验收。"""

from contextlib import contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
from secrets import token_urlsafe
from subprocess import CompletedProcess
from uuid import UUID, uuid4

from fastapi import Request
from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from app import auth, auth_routes, courses, models, permissions, video_upload
from app.main import create_app
from tests.support import add_course, add_user

_ORIGIN = "http://127.0.0.1:5173"
_MEDIA = b"synthetic mp4 fixture"


@dataclass(frozen=True)
class UploadFixture:
    client: TestClient
    teacher: auth.UserIdentity
    course_id: UUID
    password: str
    media_dir: Path

    @property
    def url(self) -> str:
        return f"/api/courses/{self.course_id}/videos"


@pytest.fixture
def upload(engine, monkeypatch, tmp_path):
    media_dir = tmp_path / "media"
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(media_dir))
    monkeypatch.setenv("VIDEO_MAX_UPLOAD_BYTES", str(len(_MEDIA)))
    monkeypatch.setenv("AUTH_COOKIE_NAME", "fixture_video_session")
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)

    def probe(command, **kwargs):
        if Path(command[-1]).read_bytes() != _MEDIA:
            return CompletedProcess(command, 1, "")
        metadata = {
            "format": {"tags": {"major_brand": "isom"}},
            "streams": [{"codec_type": "video", "codec_name": "h264"}, {"codec_type": "audio", "codec_name": "aac"}],
        }
        return CompletedProcess(command, 0, json.dumps(metadata))

    monkeypatch.setattr(video_upload.subprocess, "run", probe)
    password = token_urlsafe(24)
    teacher = auth.create_account(engine, "fixture-video-teacher", password)
    permissions.grant_course_creation_permission(engine, teacher.id)
    course_id = add_course(engine, teacher)
    with TestClient(create_app(), base_url=_ORIGIN) as client:
        yield UploadFixture(client, teacher, course_id, password, media_dir)


def _sign_in(upload, username):
    response = upload.client.post(
        "/api/auth/login", headers={"Origin": _ORIGIN}, json={"username": username, "password": upload.password},
    )
    assert response.status_code == 200


def _send_video(upload, *, body=_MEDIA, title=None, target=None, origin=_ORIGIN):
    return upload.client.post(
        target or upload.url, headers={"Origin": origin} if origin else {},
        files={"file": ("lecture.mp4", body, "video/mp4")},
        data={} if title is None else {"title": title},
    )


def _assert_no_upload(engine, upload):
    with engine.connect() as connection:
        assert connection.scalar(sa.select(sa.func.count()).select_from(models.videos)) == 0
    assert not any(path.is_file() for path in upload.media_dir.rglob("*"))


@pytest.mark.parametrize(("title", "expected"), [(None, "lecture.mp4"), ("  ", "lecture.mp4"), ("  第一讲  ", "第一讲")])
def test_teacher_upload_returns_saved_draft(engine, upload, title, expected):
    _sign_in(upload, upload.teacher.username)
    response = _send_video(upload, title=title)

    assert response.status_code == 201
    result = response.json()
    assert result == {
        "video_id": result["video_id"], "course_id": str(upload.course_id), "title": expected,
        "original_filename": "lecture.mp4", "uploaded_at": result["uploaded_at"], "video_status": "draft",
    }
    assert result["uploaded_at"].endswith("Z")
    with engine.connect() as connection:
        row = connection.execute(sa.select(models.videos)).mappings().one()
    assert row["video_id"] == UUID(result["video_id"])
    assert row["course_id"] == upload.course_id
    assert row["uploaded_by"] == upload.teacher.id
    assert row["title"] == expected
    assert row["video_status"] == "draft"
    assert row["size_bytes"] == len(_MEDIA)
    assert row["media_type"] == "video/mp4"
    assert row["storage_key"] == f"{upload.course_id}/{result['video_id']}.mp4"
    assert (upload.media_dir / row["storage_key"]).read_bytes() == _MEDIA
    assert not list(upload.media_dir.rglob("*.part"))


def test_anonymous_request_is_rejected_before_form_parsing(engine, upload, monkeypatch):
    def unexpected_parse(*args, **kwargs):
        pytest.fail("无登录会话的请求不应解析上传表单")

    monkeypatch.setattr(Request, "form", unexpected_parse)
    response = _send_video(upload)

    assert response.status_code == 401
    assert response.json() == {"detail": {"code": "AUTH_REQUIRED"}}
    _assert_no_upload(engine, upload)


@pytest.mark.parametrize("origin", [None, "http://127.0.0.1:5174"])
def test_upload_requires_same_origin(engine, upload, origin):
    _sign_in(upload, upload.teacher.username)
    response = _send_video(upload, origin=origin)

    assert response.status_code == 403
    assert response.json() == {"detail": {"code": "ORIGIN_FORBIDDEN"}}
    _assert_no_upload(engine, upload)


@pytest.mark.parametrize("role", [courses.CourseRole.TA, courses.CourseRole.STUDENT, None])
def test_upload_requires_teacher_role_in_target_course(engine, upload, role):
    account = auth.create_account(engine, "fixture-non-uploader", upload.password)
    if role is None:
        permissions.grant_course_creation_permission(engine, account.id)
        add_course(engine, account)
    else:
        courses.grant_course_role(engine, upload.course_id, account.id, role, upload.teacher.id)
    _sign_in(upload, account.username)

    response = _send_video(upload)

    assert response.status_code == 403
    assert response.json() == {"detail": {"code": "FORBIDDEN"}}
    _assert_no_upload(engine, upload)


def test_missing_course_returns_permission_denial(engine, upload):
    _sign_in(upload, upload.teacher.username)
    response = _send_video(upload, target=f"/api/courses/{uuid4()}/videos")

    assert response.status_code == 403
    assert response.json() == {"detail": {"code": "FORBIDDEN"}}
    _assert_no_upload(engine, upload)


def test_small_unsupported_media_returns_415(engine, upload):
    _sign_in(upload, upload.teacher.username)
    response = _send_video(upload, body=b"plain text")

    assert response.status_code == 415
    assert response.json() == {
        "detail": {"code": "UNSUPPORTED_VIDEO_FORMAT", "supported_formats": ["MP4（H.264 视频、AAC 音频）"]},
    }
    _assert_no_upload(engine, upload)


def test_supported_file_over_limit_returns_413(engine, upload, monkeypatch):
    _sign_in(upload, upload.teacher.username)
    max_bytes = len(_MEDIA) - 1
    monkeypatch.setenv("VIDEO_MAX_UPLOAD_BYTES", str(max_bytes))
    response = _send_video(upload)

    assert response.status_code == 413
    assert response.json() == {"detail": {"code": "VIDEO_TOO_LARGE", "max_size_bytes": max_bytes}}
    _assert_no_upload(engine, upload)


def test_malformed_id_missing_file_empty_file_and_extra_file_return_422(engine, upload):
    _sign_in(upload, upload.teacher.username)
    missing_file = upload.client.post(upload.url, headers={"Origin": _ORIGIN}, data={"title": "第一讲"})
    two_files = upload.client.post(
        upload.url, headers={"Origin": _ORIGIN},
        files=[("file", ("lecture.mp4", _MEDIA)), ("file", ("second.mp4", _MEDIA))],
    )

    for response in (
        _send_video(upload, target="/api/courses/invalid-id/videos"), missing_file, _send_video(upload, body=b""),
        two_files,
    ):
        assert response.status_code == 422
        assert response.json() == {"detail": {"code": "INVALID_REQUEST"}}
    _assert_no_upload(engine, upload)


def test_insert_failure_cleans_saved_file(engine, upload):
    _sign_in(upload, upload.teacher.username)

    @sa.event.listens_for(engine, "before_cursor_execute")
    def fail_video_insert(connection, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO videos"):
            assert len(list(upload.media_dir.rglob("*.mp4"))) == 1
            raise SQLAlchemyError("fixture insert failure")

    response = _send_video(upload)

    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "VIDEO_SERVICE_UNAVAILABLE"}}
    _assert_no_upload(engine, upload)


def test_unknown_commit_result_preserves_the_file(engine, upload, monkeypatch):
    _sign_in(upload, upload.teacher.username)
    begin = engine.begin

    @contextmanager
    def lose_commit_result():
        with begin() as connection:
            yield connection
        raise SQLAlchemyError("fixture lost commit acknowledgement")

    monkeypatch.setattr(engine, "begin", lose_commit_result)
    response = _send_video(upload)

    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "VIDEO_SERVICE_UNAVAILABLE"}}
    with engine.connect() as connection:
        storage_key = connection.scalar(sa.select(models.videos.c.storage_key))
    assert storage_key is not None
    assert (upload.media_dir / storage_key).read_bytes() == _MEDIA


def test_runtime_openapi_exposes_the_upload_contract(upload):
    schema = upload.client.get("/openapi.json").json()
    operation = schema["paths"]["/api/courses/{course_id}/videos"]["post"]
    multipart = operation["requestBody"]["content"]["multipart/form-data"]["schema"]

    assert operation["operationId"] == "uploadCourseVideo"
    assert operation["security"] == [{"SessionCookie": []}]
    assert schema["components"]["securitySchemes"]["SessionCookie"]["name"] == "fixture_video_session"
    assert multipart["required"] == ["file"]
    assert multipart["properties"]["file"]["format"] == "binary"
    assert set(operation["responses"]) == {"201", "401", "403", "413", "415", "422", "503"}


def test_uploaded_draft_is_visible_on_the_same_course_list(upload):
    _sign_in(upload, upload.teacher.username)
    created = _send_video(upload, title="第一讲")
    assert created.status_code == 201

    listed = upload.client.get(upload.url)
    assert listed.status_code == 200
    assert listed.json() == {"items": [created.json()]}
