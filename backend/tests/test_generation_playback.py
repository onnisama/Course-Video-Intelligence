"""#13 / C-07：同一课程的草稿生成故障不能阻塞已发布视频的学生播放。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from secrets import token_urlsafe
from shutil import which
from threading import Event
from unittest.mock import Mock
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from app import auth, auth_routes, course_routes, courses, generation_worker, permissions, processing_authorization
from app.generation_runner import run_generation
from app.main import create_app
from tests.generation_sample import SampleASR, SampleLLM, make_sample
from tests.support import add_video
from tests.test_content_review import _seed_review_fixture

ORIGIN = "http://127.0.0.1:5173"
FAULTS = ("asr_disconnect", "asr_rate_limit", "asr_timeout", "llm_unavailable")


@dataclass(frozen=True)
class PlaybackCase:
    app: FastAPI
    course_id: UUID
    published: UUID
    draft: UUID
    student: str
    password: str = field(repr=False)
    media: Path


def _provider_error(fault):
    if fault == "asr_disconnect":
        return ConnectionResetError()
    if fault == "asr_timeout":
        return TimeoutError()
    status = {"asr_rate_limit": 429, "llm_unavailable": 503}[fault]
    request = httpx.Request("POST", "https://fixture.invalid/")
    return httpx.HTTPStatusError("模拟服务异常", request=request, response=httpx.Response(status))


def _sign_in(client, username, password):
    response = client.post("/api/auth/login", headers={"Origin": ORIGIN}, json={
        "username": username, "password": password,
    })
    assert response.status_code == 200


@contextmanager
def generation_outage(engine, tmp_path, monkeypatch, fault):
    """在真实生成任务进入目标服务后才放行学生请求，结束后核对失败回报。"""
    if not all(which(tool) for tool in ("ffmpeg", "ffprobe")):
        pytest.skip("生成和播放合成样片需要 FFmpeg 和 FFprobe")
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    monkeypatch.setattr(course_routes, "_course_engine", lambda: engine)
    monkeypatch.setattr(generation_worker, "get_engine", lambda: engine)
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    monkeypatch.setenv("AUTH_COOKIE_NAME", "fixture_playback_isolation")
    for name in ("FFMPEG_PATH", "FFPROBE_PATH"):
        monkeypatch.delenv(name, raising=False)

    password = token_urlsafe(24)
    teacher = auth.create_account(engine, "isolation-teacher", password)
    student = auth.create_account(engine, "isolation-student", password)
    permissions.grant_course_creation_permission(engine, teacher.id)
    course_id = courses.create_course(engine, teacher.id, "软件测试与质量保障")
    courses.grant_course_role(engine, course_id, student.id, courses.CourseRole.STUDENT, teacher.id)

    def seed(status, delay):
        source = tmp_path / f"{status}.mp4"
        make_sample(source, audio_delay=delay)
        video_id = add_video(engine, course_id, teacher.id, status=status, size_bytes=source.stat().st_size)
        path = tmp_path / str(course_id) / f"{video_id}.mp4"
        path.parent.mkdir(exist_ok=True)
        source.rename(path)
        return video_id, path

    # 两段媒体内容不同。草稿保留 SampleASR 所需的完整 12 秒音轨。
    published, media = seed("published", 1)
    draft, _ = seed("draft", 0)
    processing_authorization.confirm_authorization(
        engine, course_id, draft, teacher.id,
        processing_authorization.AuthorizationInput(
            services=["asr", "llm"], data_categories=["audio", "subtitle_text"],
            recipients={"asr": "bailian", "llm": "tongji"},
            purpose="subtitle_and_chapter_generation",
        ),
    )
    entered, release = Event(), Event()
    asr, llm = Mock(wraps=SampleASR()), Mock(wraps=SampleLLM())
    target = llm.generate_chapters if fault == "llm_unavailable" else asr.transcribe

    def fail(_payload):
        # 首次失败先落库。用原视频重试，模拟服务持续不可用，直到学生播放检查完成。
        if target.call_count == 2:
            entered.set()
            if not release.wait(45):
                pytest.fail("等待播放验证超时")
        raise _provider_error(fault)

    target.side_effect = fail
    app = create_app(generation_processor=partial(run_generation, asr=asr, llm=llm))
    url = f"/api/courses/{course_id}/videos/{draft}/generation"

    def assert_failed(http, response):
        assert response.status_code == 202
        status = http.get(url).json()
        assert status["video_status"] == "draft"
        task = status["generation"]
        assert task["task_id"] == response.json()["task_id"] and task["progress"] == "failed"
        service = "章节生成" if fault == "llm_unavailable" else "语音识别"
        assert service in task["failure_reason"]
        if fault == "asr_timeout":
            assert "超时" in task["failure_reason"]

    with TestClient(app, base_url=ORIGIN) as http, ThreadPoolExecutor(max_workers=1) as pool:
        _sign_in(http, teacher.username, password)
        first = http.post(url, headers={"Origin": ORIGIN})
        assert_failed(http, first)
        # TestClient 等待 FastAPI 的后台任务完成才返回，因此教师请求单独执行。
        post = pool.submit(http.post, url + "/retry", headers={"Origin": ORIGIN})
        try:
            assert entered.wait(15), "草稿任务没有进入指定的模拟服务"
            assert http.get(url).json()["generation"]["progress"] == "processing"
            yield PlaybackCase(app, course_id, published, draft, student.username, password, media)
            assert not post.done(), "播放检查结束前生成任务已经退出"
        finally:
            release.set()
        retry = post.result(timeout=10)
        assert_failed(http, retry)
        assert retry.json()["task_id"] != first.json()["task_id"]
        assert asr.transcribe.call_count == 2
        assert llm.generate_chapters.call_count == (2 if fault == "llm_unavailable" else 0)


def _check_playback(client, case):
    course = f"/api/courses/{case.course_id}"
    listing = client.get(course + "/published-videos")
    assert listing.status_code == 200
    assert [item["video_id"] for item in listing.json()["items"]] == [str(case.published)]
    playback = f"{course}/videos/{case.published}/playback"
    media = case.media.read_bytes()
    full = client.get(playback)
    assert full.status_code == 200 and full.content == media
    partial_response = client.get(playback, headers={"Range": "bytes=1024-2047"})
    assert partial_response.status_code == 206
    assert partial_response.headers["content-range"] == f"bytes 1024-2047/{len(media)}"
    assert partial_response.content == media[1024:2048]
    hidden = client.get(f"{course}/videos/{case.draft}/playback", headers={"Range": "bytes=0-31"})
    assert hidden.status_code == 404 and hidden.json()["detail"]["code"] == "VIDEO_NOT_FOUND"


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("database", ["file_engine", pytest.param("postgres_engine", marks=pytest.mark.postgres)])
def test_published_video_plays_during_and_after_generation_failure(request, database, fault, tmp_path, monkeypatch):
    engine = request.getfixturevalue(database)
    with generation_outage(engine, tmp_path, monkeypatch, fault) as case:
        student = TestClient(case.app, base_url=ORIGIN)
        request.addfinalizer(student.close)
        _sign_in(student, case.student, case.password)
        _check_playback(student, case)
    # 沿用同一学生会话，故障落库后仍可读取原视频。
    _check_playback(student, case)


@pytest.mark.postgres
@pytest.mark.parametrize("fault", ["asr_timeout", "llm_unavailable"])
def test_confirmed_video_can_be_published_during_outage(postgres_engine, tmp_path, monkeypatch, fault):
    """ADV-02：另一份已确认的审核稿可独立发布，不增加生成服务调用。"""
    ready = _seed_review_fixture(postgres_engine, confirmation="confirmed", storage_dir=tmp_path)
    with generation_outage(postgres_engine, tmp_path, monkeypatch, fault) as case:
        publisher = auth.create_account(postgres_engine, "isolation-publisher", case.password)
        courses.add_course_teacher(postgres_engine, ready.course_id, publisher.id, ready.teacher.id)
        with closing(TestClient(case.app, base_url=ORIGIN)) as http:
            _sign_in(http, publisher.username, case.password)
            response = http.post(ready.publish_url, headers={"Origin": ORIGIN})
        assert response.status_code == 200
        assert response.json()["video_status"] == "published"
        assert response.json()["published_at"] is not None
