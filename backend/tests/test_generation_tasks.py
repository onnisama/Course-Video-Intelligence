"""#11、#12 与 #86 的任务受理、进度及回报回归。"""

from datetime import UTC, datetime, timedelta
from functools import partial
import json
from shutil import which
from threading import Event
from unittest.mock import Mock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import httpx
import pytest
import sqlalchemy as sa

from app import (
    auth, auth_routes, courses, generation_notifications, generation_tasks, generation_worker, models,
    permissions, processing_authorization,
)
from app.generation_providers import configured_processor
from app.generation_runner import run_generation
from app.main import create_app
from tests import bailian_sample
from tests.generation_sample import SampleASR, SampleLLM, make_sample
from tests.support import add_course, add_video

_ORIGIN = "http://127.0.0.1:5173"
_HEADERS = {"Origin": _ORIGIN}
_PASSWORD = "fixture-generation-only"
_SCOPE = {
    "services": ["asr", "llm"], "data_categories": ["audio", "subtitle_text"],
    "recipients": {"asr": "bailian", "llm": "tongji"},
    "purpose": "subtitle_and_chapter_generation",
}
_TASKS = models.generation_tasks


@pytest.mark.parametrize(("case", "progress", "video_status", "message"), [
    ("success", "succeeded", "pending_review", "待审核"),
    ("failure", "failed", "draft", "生成失败"),
    ("recovery", "succeeded", "pending_review", "待审核"),
    ("recovery_timeout", "failed", "draft", "生成失败"),
    ("unavailable", "succeeded", "pending_review", "待审核"),
    ("rejected", "succeeded", "pending_review", "待审核"),
    ("revoked", "succeeded", "pending_review", "待审核"),
    ("demoted", "succeeded", "pending_review", "待审核"),
    ("disabled", "succeeded", "pending_review", "待审核"),
])
def test_aurabot_notice_for_bound_active_course_staff(
    engine, scenario, tmp_path, monkeypatch, caplog, case, progress, video_status, message,
):
    teacher, course_id, _, _ = scenario
    assistant = auth.create_account(engine, "notified-assistant", _PASSWORD)
    student = auth.create_account(engine, "bound-student", _PASSWORD)
    inactive = auth.create_account(engine, "inactive-assistant", _PASSWORD)
    unbound = auth.create_account(engine, "unbound-assistant", _PASSWORD)
    other = auth.create_account(engine, "other-course-teacher", _PASSWORD)
    permissions.grant_course_creation_permission(engine, other.id)
    add_course(engine, other)
    courses.grant_course_role(engine, course_id, student.id, courses.CourseRole.STUDENT, teacher.id)
    for member in (assistant, inactive, unbound):
        courses.grant_course_role(engine, course_id, member.id, courses.CourseRole.TA, teacher.id)
    with engine.begin() as db:
        db.execute(models.users.update().where(models.users.c.id == inactive.id).values(is_active=False))
    bindings = tmp_path / "qq-fixtures.json"
    bindings.write_text(json.dumps({
        str(member.id): str(100000000000 + i)
        for i, member in enumerate((teacher, assistant, student, inactive, other), start=1)
    }), encoding="utf-8")
    monkeypatch.setenv("AURABOT_ORIGIN", "http://127.0.0.1:3080")
    monkeypatch.setenv("AURABOT_TOKEN", "fixture-token")
    monkeypatch.setenv("AURABOT_DSH_COOKIE", "fixture-session=fixture-value")
    monkeypatch.setenv("AURABOT_QQ_BINDINGS_PATH", str(bindings))
    sent = []

    def receive(request):
        assert request.url == "http://127.0.0.1:3080/aurabot/api/open/send"
        assert request.headers["Authorization"] == "Bearer fixture-token"
        assert request.headers["Cookie"] == "fixture-session=fixture-value"
        attempt, = _attempts(engine)
        assert attempt.progress == progress
        sent.append(json.loads(request.content))
        if len(sent) == 1:
            if case == "revoked":
                courses.revoke_course_role(engine, course_id, assistant.id)
            elif case == "demoted":
                courses.grant_course_role(engine, course_id, assistant.id, courses.CourseRole.STUDENT, teacher.id)
            elif case == "disabled":
                with engine.begin() as db:
                    db.execute(models.users.update().where(models.users.c.id == assistant.id).values(is_active=False))
        if case == "unavailable" and len(sent) == 1:
            raise httpx.ConnectError("fixture-private-detail", request=request)
        if case == "rejected":
            return httpx.Response(200, json={"ok": False, "message": "fixture-private-detail"})
        return httpx.Response(200, json={"ok": True, "message": "发出去了"})

    transport = httpx.MockTransport(receive)
    monkeypatch.setattr(generation_notifications, "Client", partial(httpx.Client, transport=transport))

    def processor(request, *, engine, check_send):
        if case == "failure":
            return generation_worker.GenerationFailure("生成失败。fixture-private-detail")
        if case == "recovery_timeout":
            return "reconcile"
        outcome = _persist_batch(engine, request)
        return "reconcile" if case == "recovery" else outcome

    url = _url(scenario)
    with _client(processor) as http:
        _login(http, scenario[0])
        _authorize(http, url)
        started = http.post(url + "/generation", headers=_HEADERS)
        assert started.status_code == 202
        if case in ("recovery", "recovery_timeout"):
            assert not sent
            assert generation_worker.recover_processing_tasks(
                engine, timedelta(0), on_recovered=partial(http.app.state.generation_notifier.notify, engine),
            ) == 1
        state = http.get(url + "/generation").json()
        assert state["generation"]["progress"] == progress
        assert state["video_status"] == video_status
        assert generation_worker.recover_processing_tasks(engine) == 0
    expected = ["private:100000000001"]
    if case not in ("revoked", "demoted", "disabled"):
        expected.append("private:100000000002")
    assert [payload["target"] for payload in sent] == expected
    for payload in sent:
        assert set(payload) == {"target", "text"}
        assert message in payload["text"] and started.json()["task_id"] in payload["text"]
        assert "fixture-private-detail" not in payload["text"] + caplog.text
    if progress == "failed":
        assert "登录平台" in sent[0]["text"]
        assert "请联系该课程的教师" in sent[1]["text"]
    else:
        assert all("在该课程的视频列表中打开审核" in payload["text"] for payload in sent)
    assert all(payload["target"].split(":")[1] not in caplog.text for payload in sent)
    assert "fixture-token" not in caplog.text and "fixture-value" not in caplog.text
    if case in ("unavailable", "rejected"):
        assert "AuraBot 未确认受理生成通知" in caplog.text


def test_aurabot_demo_disables_incomplete_or_non_loopback_config(tmp_path):
    configure = generation_notifications.configured_notifier
    path = tmp_path / "invalid-bindings.json"
    path.write_text(json.dumps({str(uuid4()): "not-a-qq"}), encoding="utf-8")
    configured = {"AURABOT_QQ_BINDINGS_PATH": str(path), "AURABOT_TOKEN": "fixture-token"}
    assert configure({}) is None
    assert configure({"AURABOT_TOKEN": "fixture-token"}) is None
    assert configure({**configured, "AURABOT_ORIGIN": "https://example.test"}) is None
    assert configure({**configured, "AURABOT_ORIGIN": "http://127.0.0.1:3080"}) is None


@pytest.mark.parametrize("alternate_spelling", [False, True])
def test_aurabot_rejects_duplicate_binding_keys(tmp_path, alternate_spelling):
    user_id = uuid4()
    other_key = user_id.hex if alternate_spelling else str(user_id)
    bindings = tmp_path / "duplicate-bindings.json"
    bindings.write_text(f'{{"{user_id}": "100000000001", "{other_key}": "100000000002"}}', encoding="utf-8")
    assert generation_notifications.configured_notifier({
        "AURABOT_ORIGIN": "http://127.0.0.1:3080",
        "AURABOT_TOKEN": "fixture-token",
        "AURABOT_QQ_BINDINGS_PATH": str(bindings),
    }) is None


def test_aurabot_does_not_fall_back_to_owner_without_bound_staff(engine, scenario, tmp_path, monkeypatch):
    teacher, course_id, _, _ = scenario
    student = auth.create_account(engine, "only-bound-student", _PASSWORD)
    courses.grant_course_role(engine, course_id, student.id, courses.CourseRole.STUDENT, teacher.id)
    bindings = tmp_path / "qq-fixtures.json"
    bindings.write_text(json.dumps({str(student.id): "100000000011"}), encoding="utf-8")
    monkeypatch.setenv("AURABOT_ORIGIN", "http://127.0.0.1:3080")
    monkeypatch.setenv("AURABOT_TOKEN", "fixture-token")
    monkeypatch.setenv("AURABOT_QQ_BINDINGS_PATH", str(bindings))
    connect = Mock()
    monkeypatch.setattr(generation_notifications, "Client", connect)

    with _client(lambda *_args, **_kwargs: generation_worker.GenerationFailure("模拟生成失败")) as http:
        url = _url(scenario)
        _login(http, teacher)
        _authorize(http, url)
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        assert http.get(url + "/generation").json()["generation"]["progress"] == "failed"
    connect.assert_not_called()


@pytest.fixture
def teacher_course(engine, monkeypatch, tmp_path):
    return _teacher_course(engine, monkeypatch, tmp_path)


def _teacher_course(engine, monkeypatch, tmp_path):
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    monkeypatch.setattr(generation_worker, "get_engine", lambda: engine)
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    teacher = auth.create_account(engine, "generation-teacher", _PASSWORD)
    permissions.grant_course_creation_permission(engine, teacher.id)
    return teacher, add_course(engine, teacher)


@pytest.fixture
def scenario(engine, teacher_course, tmp_path):
    teacher, course_id = teacher_course
    video_id = add_video(engine, course_id, teacher.id)
    source = tmp_path / str(course_id) / f"{video_id}.mp4"
    source.parent.mkdir()
    source.write_bytes(b"fixture-original")
    return teacher, course_id, video_id, source


def _url(scenario):
    _, course_id, video_id, _ = scenario
    return f"/api/courses/{course_id}/videos/{video_id}"


def _login(client, teacher):
    result = client.post("/api/auth/login", headers=_HEADERS, json={
        "username": teacher.username, "password": _PASSWORD,
    })
    assert result.status_code == 200


def _client(processor=None):
    return TestClient(create_app(generation_processor=processor), base_url=_ORIGIN)


def _authorize(client, url, **overrides):
    result = client.post(url + "/processing-authorization", headers=_HEADERS, json={**_SCOPE, **overrides})
    assert result.status_code == 201, result.json()
    return UUID(result.json()["authorization_id"])


def _conflict(response, expected, status=409):
    assert response.status_code == status
    assert response.json() == {"detail": {"code": expected}}
    assert response.headers["cache-control"] == "no-store"


def _attempts(engine):
    with engine.connect() as conn:
        return conn.execute(sa.select(_TASKS).order_by(_TASKS.c.attempt_no)).mappings().all()


def _persist_batch(
    engine, request, *, end=12, title="合成章节", summary="合成摘要", text="合成字幕",
    sequence_no=1, video_id=None, task_id=None, relax_fk=False, relax_checks=False,
    insert_subtitles=True, insert_chapters=True,
):
    target_video = request.video_id if video_id is None else video_id
    target_task = request.task_id if task_id is None else task_id
    # SQLite 在物理事务内切换 PRAGMA foreign_keys 为静默空操作，必须在事务外通过 AUTOCOMMIT 切换并校验恢复。
    if relax_fk or relax_checks:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as pragma_conn:
            if relax_fk:
                pragma_conn.exec_driver_sql("PRAGMA foreign_keys = OFF")
            if relax_checks:
                pragma_conn.exec_driver_sql("PRAGMA ignore_check_constraints = ON")
    try:
        with engine.begin() as conn:
            conn.execute(models.videos.update().where(models.videos.c.video_id == request.video_id).values(
                duration_seconds=12,
            ))
            common = dict(
                generation_task_id=target_task, video_id=target_video, sequence_no=sequence_no,
                start_seconds=0, end_seconds=end, updated_at=datetime.now(UTC),
            )
            if insert_subtitles:
                conn.execute(models.subtitle_segments.insert().values(**common, segment_id=uuid4(), text=text))
            if insert_chapters:
                conn.execute(models.chapters.insert().values(**common, chapter_id=uuid4(), title=title, summary=summary))
    finally:
        if relax_fk or relax_checks:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as pragma_conn:
                if relax_checks:
                    pragma_conn.exec_driver_sql("PRAGMA ignore_check_constraints = OFF")
                if relax_fk:
                    pragma_conn.exec_driver_sql("PRAGMA foreign_keys = ON")
                    assert pragma_conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
    return generation_worker.GenerationSuccess(
        request.task_id, int(insert_subtitles), int(insert_chapters), 12,
    )


def test_get_without_task_and_unconfigured_processor_does_not_create_task(engine, scenario):
    url = _url(scenario)
    with _client() as http:
        _login(http, scenario[0])
        assert http.get(url + "/generation").json() == {"generation": None, "video_status": "draft"}
        _authorize(http, url)
        _conflict(http.post(url + "/generation", headers=_HEADERS), "VIDEO_SERVICE_UNAVAILABLE", 503)
        _conflict(http.post(url + "/generation/retry", headers=_HEADERS), "TASK_NOT_RETRYABLE")
    assert not _attempts(engine)


@pytest.fixture(scope="module")
def sample_mp4(tmp_path_factory):
    if not all(which(tool) for tool in ("ffmpeg", "ffprobe")):
        pytest.skip("合成样片需要 FFmpeg 和 FFprobe")
    source = tmp_path_factory.mktemp("sample") / "generation.mp4"
    make_sample(source)
    return source.read_bytes()


@pytest.mark.parametrize("key, value", [
    ("BAILIAN_WORKSPACE_ID", "invalid"),
    ("BAILIAN_ASR_TIMEOUT_SECONDS", "0"),
    ("DEEPSEEK_TIMEOUT_SECONDS", "abc"),
])
def test_invalid_generation_config_keeps_playback_available(
    engine, scenario, sample_mp4, monkeypatch, caplog, key, value,
):
    """按实际入口加载错误配置，教师不能派发新任务，学生仍可播放已发布视频。"""
    import runpy

    from app import database, main

    teacher, course, video, source = scenario
    student = auth.create_account(engine, "playback-student", _PASSWORD)
    courses.grant_course_role(engine, course, student.id, courses.CourseRole.STUDENT, teacher.id)
    published = add_video(engine, course, teacher.id, status="published", size_bytes=len(sample_mp4))
    source.with_name(f"{published}.mp4").write_bytes(sample_mp4)
    connect, school, dispatch = Mock(), Mock(), Mock()
    monkeypatch.setattr("app.bailian_asr._DirectConnection", connect)
    monkeypatch.setattr("app.tongji_generation.TongjiServices._post", school)
    monkeypatch.setattr(generation_worker, "dispatch", dispatch)
    with monkeypatch.context() as config:
        config.setattr(database, "load_settings", lambda: {**bailian_sample.SETTINGS, key: value})
        app = runpy.run_path(main.__file__)["app"]

    url = _url(scenario)
    with TestClient(app, base_url=_ORIGIN) as http:
        assert http.get("/api/health").status_code == 200
        _login(http, teacher)
        _authorize(http, url)
        _conflict(http.post(url + "/generation", headers=_HEADERS), "VIDEO_SERVICE_UNAVAILABLE", 503)
        assert not _attempts(engine)
        previous = generation_tasks.admit_generation(engine, course, video, retry=False, processor_ready=True)
        generation_worker.record_outcome(engine, previous, generation_worker.GenerationFailure("模拟历史失败"))
        _conflict(http.post(url + "/generation/retry", headers=_HEADERS), "VIDEO_SERVICE_UNAVAILABLE", 503)
        attempt, = _attempts(engine)
        assert attempt["task_id"] == previous.task_id and attempt["progress"] == "failed"

        _login(http, student)
        listing = http.get(f"/api/courses/{course}/published-videos")
        assert listing.status_code == 200
        assert [item["video_id"] for item in listing.json()["items"]] == [str(published)]
        media = f"/api/courses/{course}/videos/{published}/playback"
        full = http.get(media)
        assert full.status_code == 200 and full.content == sample_mp4
        part = http.get(media, headers={"Range": "bytes=0-31"})
        assert part.status_code == 206 and part.content == sample_mp4[:32]
        assert part.headers["content-range"] == f"bytes 0-31/{len(sample_mp4)}"
    dispatch.assert_not_called()
    connect.assert_not_called()
    school.assert_not_called()
    assert "school-fixture" not in caplog.text and "speech-fixture" not in caplog.text


@pytest.mark.parametrize("case", ["first", "asr_timeout", "revoked", "lost_callback"])
def test_media_handoff(engine, teacher_course, tmp_path, sample_mp4, monkeypatch, case):
    """#86 与 #11/#12 的真实接口交接。仅模拟外部服务及指定故障。"""
    teacher, course_id = teacher_course
    asr, llm = Mock(wraps=SampleASR()), Mock(wraps=SampleLLM())
    processor = partial(run_generation, asr=asr, llm=llm)
    for name in ("FFMPEG_PATH", "FFPROBE_PATH", "VIDEO_MAX_UPLOAD_BYTES"):
        monkeypatch.delenv(name, raising=False)
    with _client(processor) as http:
        _login(http, teacher)
        videos = f"/api/courses/{course_id}/videos"
        upload = http.post(videos, headers=_HEADERS, files={"file": ("test.mp4", sample_mp4, "video/mp4")})
        assert upload.status_code == 201
        video_id = UUID(upload.json()["video_id"])
        url = f"{videos}/{video_id}"
        generate = url + "/generation"
        _conflict(http.post(generate, headers=_HEADERS), "AUTHORIZATION_MISSING")
        assert not _attempts(engine)
        asr.transcribe.assert_not_called()
        llm.generate_chapters.assert_not_called()
        original_auth = _authorize(http, url)

        def revoke_after_asr(audio):
            lines = SampleASR().transcribe(audio)
            processing_authorization.revoke_authorization(engine, course_id, video_id, teacher.id)
            return lines

        if case == "asr_timeout":
            asr.transcribe.side_effect = TimeoutError()
        if case == "revoked":
            asr.transcribe.side_effect = revoke_after_asr
        with monkeypatch.context() as patch:
            if case == "lost_callback":
                lost = Mock(side_effect=sa.exc.SQLAlchemyError("模拟回报中断"))
                patch.setattr(generation_worker, "record_outcome", lost)
            first = http.post(generate, headers=_HEADERS)
        assert first.status_code == 202
        current = http.get(generate).json()
        if case == "lost_callback":
            lost.assert_called_once()
            assert current["generation"]["progress"] == "processing" and current["video_status"] == "draft"
            _conflict(http.post(generate + "/retry", headers=_HEADERS), "TASK_IN_PROGRESS")
            assert http.get(url + "/preview").status_code == 404
            assert generation_worker.recover_processing_tasks(engine) == 1
            assert generation_worker.recover_processing_tasks(engine) == 0
        elif case in ("asr_timeout", "revoked"):
            assert current["generation"]["progress"] == "failed" and current["video_status"] == "draft"
            assert ("语音识别超时" if case == "asr_timeout" else "已撤销") in current["generation"]["failure_reason"]
            llm.generate_chapters.assert_not_called()
            if case == "revoked":
                _conflict(http.post(generate + "/retry", headers=_HEADERS), "AUTHORIZATION_MISSING")
            renewed = _authorize(http, url)
            asr.transcribe.side_effect = None
            retry = http.post(generate + "/retry", headers=_HEADERS)
            assert retry.status_code == 202 and retry.json()["attempt_no"] == 2
            assert retry.json()["task_id"] != first.json()["task_id"]
            assert [task.authorization_id for task in _attempts(engine)] == [original_auth, renewed]

        completed = http.get(generate).json()
        assert completed["generation"]["progress"] == "succeeded" and completed["video_status"] == "pending_review"
        preview = http.get(url + "/preview", headers={"Range": "bytes=0-31"})
        assert preview.status_code == 206 and preview.content == sample_mp4[:32]
        assert preview.headers["content-range"] == f"bytes 0-31/{len(sample_mp4)}"
        _conflict(http.post(generate + "/retry", headers=_HEADERS), "TASK_NOT_RETRYABLE")
        assert asr.transcribe.call_count == (2 if case in ("asr_timeout", "revoked") else 1)
        assert llm.generate_chapters.call_count == 1
        assert (tmp_path / str(course_id) / f"{video_id}.mp4").read_bytes() == sample_mp4
        with engine.connect() as db:
            assert db.scalar(sa.select(models.videos.c.duration_seconds).where(models.videos.c.video_id == video_id)) == 12
            for table, count in ((models.subtitle_segments, 2), (models.chapters, 1)):
                entries = db.execute(sa.select(table).where(table.c.video_id == video_id)).all()
                assert len(entries) == count
                assert all(row.confirmation == "pending" and row.version == 1
                           and str(row.generation_task_id) == completed["generation"]["task_id"] for row in entries)


@pytest.mark.parametrize("who", [
    None, {}, {"asr": "tongji", "llm": "tongji"}, {"asr": "bailian"}, {"asr": "bailian", "llm": "other"},
])
@pytest.mark.parametrize("retry", [False, True])
def test_missing_or_unconfirmed_recipients_block_before_dispatch(engine, scenario, monkeypatch, who, retry):
    teacher, course, video, _ = scenario
    url = _url(scenario)
    connect = Mock()
    school = Mock()
    monkeypatch.setattr("app.bailian_asr._DirectConnection", connect)
    lookup = None if who is None else lambda db, vid, aid: who
    processor = configured_processor(
        bailian_sample.SETTINGS, recipients_for=lookup, transport=httpx.MockTransport(school),
    )
    with _client(processor) as http:
        _login(http, teacher)
        _authorize(http, url)
        if retry:
            failed = generation_tasks.admit_generation(engine, course, video, retry=False, processor_ready=True)
            generation_worker.record_outcome(engine, failed, generation_worker.GenerationFailure("模拟失败"))
        path = url + ("/generation/retry" if retry else "/generation")
        _conflict(http.post(path, headers=_HEADERS), "AUTHORIZATION_SCOPE_INSUFFICIENT")
    connect.assert_not_called()
    school.assert_not_called()
    assert len(_attempts(engine)) == int(retry)


@pytest.mark.parametrize("database", ["engine", pytest.param("postgres_engine", marks=pytest.mark.postgres)])
@pytest.mark.parametrize("case", [
    "ok", "during_audio", "after_asr", "after_edit", "invalid_edit", "bad_chapters",
    "renew", "changed_recipient", "limited", "server_timeout",
])
def test_bailian_handoff(request, database, sample_mp4, tmp_path, case, monkeypatch, caplog):
    """真实抽音、授权和入库。仅替换百炼的 WebSocket 连接和学校的 HTTP 传输。"""
    engine = request.getfixturevalue(database)
    teacher, course = _teacher_course(engine, monkeypatch, tmp_path)
    inputs = []
    ws = bailian_sample.Socket(bailian_sample.sentence())
    connect = Mock(return_value=ws)
    monkeypatch.setattr("app.bailian_asr._DirectConnection", connect)
    original_send = ws.send

    approvals = {}

    def revoke():
        processing_authorization.revoke_authorization(engine, course, video, teacher.id)

    async def send(data):
        await original_send(data)
        if case == "server_timeout" and isinstance(data, bytes) and len(ws.chunks) == 120:
            ws.event("task-failed", error_code="CLIENT_ERROR", error_message="request timeout after 23 seconds.")
        if case == "during_audio" and len(ws.chunks) == 100:
            revoke()
        if len(ws.commands) == 2:
            if case == "after_asr":
                revoke()
            if case == "renew":
                processing_authorization.confirm_authorization(
                    engine, course, video, teacher.id, processing_authorization.AuthorizationInput(**_SCOPE),
                )
            if case == "changed_recipient":
                approvals.clear()

    ws.send = send

    def school(r):
        assert str(r.url) == "https://agi.tongji.edu.cn/v1/chat/completions"
        assert r.headers["authorization"] == "Bearer school-fixture"
        body = json.loads(r.content)
        assert body["model"] == "DeepSeek-V4.1-Flash"
        inputs.append(json.loads(body["messages"][1]["content"]))
        if len(inputs) == 1:
            if case == "after_edit":
                revoke()
            if case == "limited":
                return httpx.Response(429, text="private limit details")
            payload = {"subtitles": [{"id": 1, "text": "今天讲测试。"}, {"id": 2, "text": "检查 ASR。"}]}
            if case == "invalid_edit":
                payload["subtitles"][1]["id"] = 1
        else:
            payload = {"chapters": [{"title": "测试", "summary": "核对字幕", "first": 1,
                                     "last": 1 if case == "bad_chapters" else 2}]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})

    processor = configured_processor(
        bailian_sample.SETTINGS, transport=httpx.MockTransport(school),
        recipients_for=lambda db, vid, aid: approvals.get((vid, aid)),
    )
    with _client(processor) as http:
        _login(http, teacher)
        videos = f"/api/courses/{course}/videos"
        upload = http.post(videos, headers=_HEADERS, files={"file": ("hidden.mp4", sample_mp4, "video/mp4")})
        assert upload.status_code == 201
        video = UUID(upload.json()["video_id"])
        url = f"{videos}/{video}"
        _conflict(http.post(url + "/generation", headers=_HEADERS), "AUTHORIZATION_MISSING")
        connect.assert_not_called()
        approval = _authorize(http, url)
        approvals[video, approval] = {"asr": "bailian", "llm": "tongji"}
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        state = http.get(url + "/generation").json()
    connect.assert_called_once()
    assert ws.closed and len(ws.chunks) == (100 if case == "during_audio" else 120)
    assert len(inputs) == {
        "during_audio": 0, "after_asr": 0, "renew": 0, "changed_recipient": 0, "server_timeout": 0,
        "after_edit": 1, "invalid_edit": 1, "limited": 1,
    }.get(case, 2)
    assert (tmp_path / str(course) / f"{video}.mp4").read_bytes() == sample_mp4
    assert all(s not in caplog.text + str(state) for s in (
        "school-fixture", "speech-fixture", "今天讲测式", "检查 ASR", "hidden.mp4",
    ))
    with engine.connect() as db:
        subs = db.execute(sa.select(models.subtitle_segments).order_by(models.subtitle_segments.c.sequence_no)).all()
        chapters = db.execute(sa.select(models.chapters)).all()
    if case != "ok":
        assert state["video_status"] == "draft" and state["generation"]["progress"] == "failed"
        reason = state["generation"]["failure_reason"]
        if case in {"during_audio", "after_asr", "after_edit", "renew"}:
            assert "已撤销" in reason
        if case == "changed_recipient":
            assert "接收平台" in reason
        if case == "limited":
            assert "受限" in reason and "private" not in reason
        if case == "server_timeout":
            assert reason == "语音识别超时，请稍后重试。"
            assert "request timeout" not in caplog.text + str(state)
            assert "CLIENT_ERROR" not in caplog.text + str(state)
        assert not subs and not chapters
        return
    assert state["generation"]["progress"] == "succeeded" and state["video_status"] == "pending_review"
    assert inputs == [
        [{"id": 1, "text": "今天讲测式。"}, {"id": 2, "text": "检查 ASR！"}],
        [{"id": 1, "text": "今天讲测试。"}, {"id": 2, "text": "检查 ASR。"}],
    ]
    assert [(s.text, float(s.start_seconds), float(s.end_seconds)) for s in subs] == [
        ("今天讲测试。", 0.3, 1.23), ("检查 ASR。", 1.59, 2.8),
    ]
    chapter, = chapters
    assert chapter.start_seconds == subs[0].start_seconds and chapter.end_seconds == subs[-1].end_seconds
    assert all(row.confirmation == "pending" and row.version == 1
               and str(row.generation_task_id) == state["generation"]["task_id"] for row in subs + chapters)


@pytest.mark.parametrize("database", ["engine", pytest.param("postgres_engine", marks=pytest.mark.postgres)])
def test_bailian_handoff_with_persisted_recipients(request, database, sample_mp4, tmp_path, monkeypatch):
    """接入真实 recipients_for 查询，验证新授权放行、历史空 recipients 阻止首次生成与重试。"""
    engine = request.getfixturevalue(database)
    teacher, course = _teacher_course(engine, monkeypatch, tmp_path)
    ws = bailian_sample.Socket(bailian_sample.sentence())
    connect = Mock(return_value=ws)
    monkeypatch.setattr("app.bailian_asr._DirectConnection", connect)

    calls = 0

    def school(req):
        nonlocal calls
        calls += 1
        if calls == 1:
            payload = {"subtitles": [{"id": 1, "text": "今天讲测试。"}, {"id": 2, "text": "检查 ASR。"}]}
        else:
            payload = {"chapters": [{"title": "测试", "summary": "核对字幕", "first": 1, "last": 2}]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})

    processor = configured_processor(
        bailian_sample.SETTINGS,
        recipients_for=processing_authorization.recipients_for,
        transport=httpx.MockTransport(school),
    )
    with _client(processor) as http:
        _login(http, teacher)
        videos = f"/api/courses/{course}/videos"
        upload = http.post(videos, headers=_HEADERS, files={"file": ("legacy.mp4", sample_mp4, "video/mp4")})
        assert upload.status_code == 201
        video = UUID(upload.json()["video_id"])
        url = f"{videos}/{video}"
        legacy_auth = _authorize(http, url)
        with engine.begin() as db:
            db.execute(
                models.external_processing_authorizations.update()
                .where(models.external_processing_authorizations.c.authorization_id == legacy_auth)
                .values(recipients=sa.null())
            )
        _conflict(http.post(url + "/generation", headers=_HEADERS), "AUTHORIZATION_SCOPE_INSUFFICIENT")
        assert not _attempts(engine)

        # 模拟历史上已失败的任务，验证旧授权缺失 recipients 时重试也被拒绝。
        with engine.begin() as db:
            now = datetime.now(UTC)
            db.execute(models.generation_tasks.insert().values(
                task_id=uuid4(), video_id=video, attempt_no=1, authorization_id=legacy_auth,
                progress="failed", started_at=now, finished_at=now, failure_reason="模拟历史失败",
            ))
        _conflict(http.post(url + "/generation/retry", headers=_HEADERS), "AUTHORIZATION_SCOPE_INSUFFICIENT")
        assert len(_attempts(engine)) == 1
        connect.assert_not_called()

        renewed = _authorize(http, url)
        assert renewed != legacy_auth
        started = http.post(url + "/generation/retry", headers=_HEADERS)
        assert started.status_code == 202 and started.json()["attempt_no"] == 2
        state = http.get(url + "/generation").json()
        assert state["generation"]["progress"] == "succeeded" and state["video_status"] == "pending_review"
    connect.assert_called_once()


def test_main_wires_processing_authorization_recipients_for(monkeypatch):
    import importlib

    from app import database, generation_providers, main as app_main

    captured = {}

    def fake_configured_processor(settings, *, recipients_for=None, transport=None):
        captured["recipients_for"] = recipients_for
        return None

    monkeypatch.setattr(generation_providers, "configured_processor", fake_configured_processor)
    monkeypatch.setattr(database, "load_settings", lambda: {})
    try:
        importlib.reload(app_main)
        assert captured["recipients_for"] is processing_authorization.recipients_for
    finally:
        monkeypatch.undo()
        importlib.reload(app_main)


def test_unknown_outcome_warns_without_leaking_payload_or_marking_failed(engine, scenario, caplog):
    with _client(Mock(return_value="private result")) as http:
        _login(http, scenario[0])
        url = _url(scenario)
        _authorize(http, url)
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        assert http.get(url + "/generation").json()["generation"]["progress"] == "processing"
    assert "Unknown generation outcome" in caplog.text and "private result" not in caplog.text


def test_start_dispatches_after_commit_and_success_opens_review(engine, scenario):
    asr, llm = Mock(return_value="合成字幕"), Mock()

    def processor(request, *, engine, check_send):
        assert _attempts(engine)[0]["progress"] == "processing"
        check_send(request, "asr", "audio")
        text = asr(b"fixture audio")
        check_send(request, "llm", "subtitle_text")
        llm(text)
        return _persist_batch(engine, request)

    url = _url(scenario)
    with _client(processor) as http:
        _login(http, scenario[0])
        authorization_id = _authorize(http, url)
        issued = http.post(url + "/generation", headers=_HEADERS)
        assert issued.status_code == 202
        task_id = issued.json()["task_id"]
        assert issued.json() == {
            "task_id": task_id, "attempt_no": 1, "progress": "processing", "video_status": "draft",
        }
        shown = http.get(url + "/generation")
        assert shown.headers["cache-control"] == "no-store"
        assert shown.json()["video_status"] == "pending_review"
        assert shown.json()["generation"]["progress"] == "succeeded"
        assert shown.json()["generation"]["finished_at"]
        assert shown.json()["generation"]["failure_reason"] is None
        assert "storage_key" not in shown.text and "authorization_id" not in shown.text
        _conflict(http.post(url + "/generation/retry", headers=_HEADERS), "TASK_NOT_RETRYABLE")
    assert _attempts(engine)[0]["authorization_id"] == authorization_id
    asr.assert_called_once_with(b"fixture audio")
    llm.assert_called_once_with("合成字幕")


def test_retry_keeps_original_video_history_and_binds_renewed_authorization(engine, scenario):
    received = []

    def processor(request, *, engine, check_send):
        received.append(request)
        if request.attempt_no == 1:
            return generation_worker.GenerationFailure("转写失败，请使用原视频重试。")
        check_send(request, "asr", "audio")
        return _persist_batch(engine, request)

    url = _url(scenario)
    with _client(processor) as http:
        _login(http, scenario[0])
        initial_auth = _authorize(http, url)
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        current = http.get(url + "/generation").json()
        assert current["video_status"] == "draft"
        assert current["generation"]["progress"] == "failed"
        assert current["generation"]["failure_reason"] == "转写失败，请使用原视频重试。"
        renewed = _authorize(http, url)
        retried = http.post(url + "/generation/retry", headers=_HEADERS)
        assert retried.status_code == 202 and retried.json()["attempt_no"] == 2
        latest = http.get(url + "/generation").json()
        assert latest["generation"]["task_id"] == retried.json()["task_id"]
        assert latest["video_status"] == "pending_review"

    first, second = received
    assert first.task_id != second.task_id
    assert first.video_id == second.video_id == scenario[2]
    assert first.storage_key == second.storage_key
    assert first.authorization_id == initial_auth and second.authorization_id == renewed
    assert scenario[3].read_bytes() == b"fixture-original"
    assert not generation_worker.record_outcome(engine, first, generation_worker.GenerationFailure("迟到的失败"))
    assert [row["progress"] for row in _attempts(engine)] == ["failed", "succeeded"]


@pytest.mark.parametrize(("change", "code"), [
    ("revoked", "AUTHORIZATION_MISSING"),
    ("missing_file", "TASK_NOT_RETRYABLE"),
    ("published", "TASK_NOT_RETRYABLE"),
])
def test_blocked_retry_preserves_failed_history_and_does_not_dispatch(engine, scenario, change, code):
    processor = Mock(return_value=generation_worker.GenerationFailure("转写失败。"))
    url = _url(scenario)
    with _client(processor) as http:
        _login(http, scenario[0])
        _authorize(http, url)
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        saved = _attempts(engine)
        if change == "revoked":
            assert http.delete(url + "/processing-authorization", headers=_HEADERS).status_code == 204
        elif change == "missing_file":
            scenario[3].unlink()
        else:
            with engine.begin() as conn:
                conn.execute(models.videos.update().values(video_status="published"))
        _conflict(http.post(url + "/generation/retry", headers=_HEADERS), code)
        assert _attempts(engine) == saved
        assert http.get(url + "/generation").json()["video_status"] == (
            "published" if change == "published" else "draft"
        )
    processor.assert_called_once()


@pytest.mark.parametrize("setup, code", [
    ("missing", "AUTHORIZATION_MISSING"), ("revoked", "AUTHORIZATION_MISSING"),
    ("purpose", "AUTHORIZATION_SCOPE_INSUFFICIENT"), ("source", "TASK_NOT_RETRYABLE"),
])
def test_rejected_admission_does_not_dispatch_or_write(engine, scenario, setup, code):
    processor = Mock()
    url = _url(scenario)
    with _client(processor) as http:
        _login(http, scenario[0])
        if setup in ("revoked", "source"):
            _authorize(http, url)
        if setup == "revoked":
            assert http.delete(url + "/processing-authorization", headers=_HEADERS).status_code == 204
        if setup == "purpose":
            _authorize(http, url, purpose="subtitle_generation")
        if setup == "source":
            scenario[3].unlink()
        _conflict(http.post(url + "/generation", headers=_HEADERS), code)
    assert not _attempts(engine)
    processor.assert_not_called()


def test_processing_cannot_be_restarted_or_retried_and_progress_read_is_passive(engine, scenario):
    processor = Mock(side_effect=RuntimeError("模拟完整回报中断"))
    url = _url(scenario)
    with _client(processor) as http:
        _login(http, scenario[0])
        _authorize(http, url)
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        original = _attempts(engine)
        for suffix in ("/generation", "/generation/retry"):
            _conflict(http.post(url + suffix, headers=_HEADERS), "TASK_IN_PROGRESS")
        assert http.get(url + "/generation").json()["generation"]["progress"] == "processing"
        assert _attempts(engine) == original
    processor.assert_called_once()


@pytest.mark.parametrize("change", ["processing_finishes", "later_attempt_fails"])
def test_retry_does_not_use_a_failure_that_appeared_while_waiting_for_lock(engine, scenario, monkeypatch, change):
    processor = Mock(side_effect=RuntimeError("模拟回报尚未到达"))
    url = _url(scenario)
    with _client(processor) as http:
        _login(http, scenario[0])
        _authorize(http, url)
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        first = processor.call_args.args[0]
        if change == "later_attempt_fails":
            assert generation_worker.record_outcome(engine, first, generation_worker.GenerationFailure("首次失败。"))

        real_lock = generation_tasks.locked_video

        def transition_before_lock(connection, video_id, course_id=None):
            now = datetime.now(UTC)
            if change == "processing_finishes":
                connection.execute(_TASKS.update().where(_TASKS.c.task_id == first.task_id).values(
                    progress="failed", finished_at=now, failure_reason="锁等待期间失败。",
                ))
            else:
                connection.execute(_TASKS.insert().values(
                    task_id=uuid4(), video_id=video_id, attempt_no=2, authorization_id=first.authorization_id,
                    progress="failed", started_at=now, finished_at=now, failure_reason="另一尝试已经失败。",
                ))
            return real_lock(connection, video_id, course_id)

        with monkeypatch.context() as patch:
            patch.setattr(generation_tasks, "locked_video", transition_before_lock)
            rejected = http.post(url + "/generation/retry", headers=_HEADERS)
        expected = "TASK_IN_PROGRESS" if change == "processing_finishes" else "TASK_NOT_RETRYABLE"
        _conflict(rejected, expected)
        assert _attempts(engine)[-1]["attempt_no"] == 1
    processor.assert_called_once()


def test_get_start_and_retry_check_role_origin_and_video_ownership(engine, scenario):
    teacher, course_id, video_id, _ = scenario
    url = _url(scenario)
    with _client() as http:
        _conflict(http.get(url + "/generation"), "AUTH_REQUIRED", 401)
        _conflict(http.post(url + "/generation", headers=_HEADERS), "AUTH_REQUIRED", 401)
        _conflict(http.post(url + "/generation/retry", headers=_HEADERS), "AUTH_REQUIRED", 401)

        student = auth.create_account(engine, "generation-student", _PASSWORD)
        courses.grant_course_role(engine, course_id, student.id, courses.CourseRole.STUDENT, teacher.id)
        assistant = auth.create_account(engine, "generation-assistant", _PASSWORD)
        courses.grant_course_role(engine, course_id, assistant.id, courses.CourseRole.TA, teacher.id)
        outside_teacher = auth.create_account(engine, "generation-outside-teacher", _PASSWORD)
        permissions.grant_course_creation_permission(engine, outside_teacher.id)
        add_course(engine, outside_teacher)

        for actor in (student, assistant, outside_teacher):
            _login(http, actor)
            _conflict(http.get(url + "/generation"), "FORBIDDEN", 403)
            _conflict(http.post(url + "/generation", headers=_HEADERS), "FORBIDDEN", 403)
            _conflict(http.post(url + "/generation/retry", headers=_HEADERS), "FORBIDDEN", 403)

        _login(http, teacher)
        _conflict(http.post(url + "/generation", headers={"Origin": "https://other.example"}), "ORIGIN_FORBIDDEN", 403)
        _conflict(
            http.post(url + "/generation/retry", headers={"Origin": "https://other.example"}),
            "ORIGIN_FORBIDDEN", 403,
        )
        other_course = add_course(engine, teacher)
        wrong_video = f"/api/courses/{other_course}/videos/{video_id}/generation"
        _conflict(http.get(wrong_video), "VIDEO_NOT_FOUND", 404)
        _conflict(http.post(wrong_video, headers=_HEADERS), "VIDEO_NOT_FOUND", 404)
        _conflict(http.post(wrong_video + "/retry", headers=_HEADERS), "VIDEO_NOT_FOUND", 404)
    assert not _attempts(engine)


@pytest.mark.parametrize("batch, result", [
    ("complete", "succeeded"),
    ("max_lengths_with_unicode_space", "succeeded"),
    ("bad_end", "failed"),
    ("unicode_blank", "failed"),
    ("nul_text", "failed"),
    ("missing_chapters", "failed"),
    ("missing_subtitles", "failed"),
    ("mixed_batch_same_video", "failed"),
    ("mixed_chapter_batch_same_video", "failed"),
    ("mixed_video_same_task", "failed"),
    ("title_too_long", "failed"),
    ("summary_too_long", "failed"),
    ("missing", "failed"),
])
def test_recovery_validates_database_batch_and_never_dispatches(engine, scenario, batch, result):
    teacher, course_id, video_id, _ = scenario
    url = _url(scenario)
    processor = Mock(side_effect=RuntimeError("模拟回报丢失"))
    with _client(processor) as http:
        _login(http, teacher)
        auth_id = _authorize(http, url)
        if batch in ("mixed_batch_same_video", "mixed_chapter_batch_same_video"):
            old_task_id = uuid4()
            now = datetime.now(UTC)
            with engine.begin() as conn:
                conn.execute(_TASKS.insert().values(
                    task_id=old_task_id, video_id=video_id, attempt_no=1, progress="failed",
                    failure_reason="历史尝试残留。", authorization_id=auth_id, started_at=now, finished_at=now,
                ))
            assert http.post(url + "/generation/retry", headers=_HEADERS).status_code == 202
        else:
            assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        request = processor.call_args.args[0]
        if batch == "complete":
            _persist_batch(engine, request)
        elif batch == "max_lengths_with_unicode_space":
            # SQLite 与 PostgreSQL 的 trim() 均仅裁剪 ASCII 空格，临时放宽检查约束以验证 _verify_batch 的 Unicode strip 语义。
            _persist_batch(
                engine, request,
                title="\u3000" + ("标" * 200) + "\t\n",
                summary="\u00a0" + ("摘" * 2000) + "\u3000",
                relax_checks=True,
            )
        elif batch == "bad_end":
            _persist_batch(engine, request, end=13)
        elif batch == "unicode_blank":
            _persist_batch(engine, request, summary="\u3000\t\n\u00a0")
        elif batch == "nul_text":
            _persist_batch(engine, request, text="含\x00字幕")
        elif batch == "missing_chapters":
            _persist_batch(engine, request, insert_chapters=False)
        elif batch == "missing_subtitles":
            _persist_batch(engine, request, insert_subtitles=False)
        elif batch == "mixed_batch_same_video":
            _persist_batch(engine, request, sequence_no=2, task_id=old_task_id)
            _persist_batch(engine, request, sequence_no=1)
        elif batch == "mixed_chapter_batch_same_video":
            _persist_batch(engine, request, sequence_no=1)
            with engine.begin() as conn:
                conn.execute(models.chapters.insert().values(
                    chapter_id=uuid4(), generation_task_id=old_task_id, video_id=video_id, sequence_no=2,
                    title="历史残留章节", summary="历史残留摘要",
                    start_seconds=0, end_seconds=12, updated_at=datetime.now(UTC),
                ))
        elif batch == "mixed_video_same_task":
            other_video = add_video(engine, course_id, teacher.id)
            _persist_batch(engine, request, sequence_no=1)
            _persist_batch(engine, request, sequence_no=1, video_id=other_video, relax_fk=True)
        elif batch == "title_too_long":
            _persist_batch(engine, request, title="\u3000" + ("标" * 201) + "\u3000", relax_checks=True)
        elif batch == "summary_too_long":
            _persist_batch(engine, request, summary="\n" + ("摘" * 2001) + "\t", relax_checks=True)

        if result == "failed":
            # 路径 1：收到成功回报但批次不完整，不得推进至待审核。
            assert not generation_worker.record_outcome(
                engine, request, generation_worker.GenerationSuccess(request.task_id, 1, 1, 12),
            )
            if batch == "mixed_video_same_task":
                # 即使回报数量与跨视频总行数一致，也必须因 video_id 不匹配被拒收。
                assert not generation_worker.record_outcome(
                    engine, request, generation_worker.GenerationSuccess(request.task_id, 2, 2, 12),
                )
            # 路径 2：回报丢失且未到超时阈值时维持 processing + draft。
            assert generation_worker.recover_processing_tasks(engine, timedelta(seconds=60)) == 0
            pending = http.get(url + "/generation").json()
            assert pending["generation"]["progress"] == "processing"
            assert pending["video_status"] == "draft"

        assert generation_worker.recover_processing_tasks(engine, timedelta(0)) == 1
        assert generation_worker.recover_processing_tasks(engine, timedelta(0)) == 0
        status = http.get(url + "/generation").json()
        assert status["generation"]["progress"] == result
        assert status["video_status"] == ("pending_review" if result == "succeeded" else "draft")
        assert status["generation"]["finished_at"] is not None
        if result == "failed":
            assert status["generation"]["failure_reason"]
        assert not generation_worker.record_outcome(
            engine, request, generation_worker.GenerationSuccess(request.task_id, 1, 1, 12),
        )
        assert not generation_worker.record_outcome(engine, request, generation_worker.GenerationFailure("迟到回报"))
        if batch == "missing":
            retry = http.post(url + "/generation/retry", headers=_HEADERS)
            assert retry.status_code == 202 and retry.json()["attempt_no"] == 2
            assert processor.call_count == 2
        else:
            processor.assert_called_once()


def test_valid_text_rejects_nul_blank_overlength_and_lone_surrogate():
    assert generation_worker._valid_text("正常标题 😀", 200)
    assert generation_worker._valid_text("\u3000" + ("标" * 200) + "\t\n", 200)
    assert not generation_worker._valid_text(None)
    assert not generation_worker._valid_text(123)
    assert not generation_worker._valid_text("   \u3000\t\n")
    assert not generation_worker._valid_text("含\x00字符")
    assert not generation_worker._valid_text("异常\ud800标题")
    assert not generation_worker._valid_text("标" * 201, 200)


@pytest.mark.parametrize("entry", ["first", "retry"])
@pytest.mark.parametrize("problem, status, code", [
    ("empty_file", 409, "TASK_NOT_RETRYABLE"),
    ("storage_unavailable", 503, "VIDEO_SERVICE_UNAVAILABLE"),
])
def test_admission_blocks_empty_file_and_unavailable_storage(
    engine, scenario, monkeypatch, tmp_path, entry, problem, status, code,
):
    teacher, _, _, source = scenario
    url = _url(scenario)
    processor = Mock(return_value=generation_worker.GenerationFailure("首次处理失败。"))
    with _client(processor) as http:
        _login(http, teacher)
        _authorize(http, url)
        if entry == "retry":
            assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
            before = _attempts(engine)
            endpoint = url + "/generation/retry"
            expected_calls = 1
        else:
            before = []
            endpoint = url + "/generation"
            expected_calls = 0

        if problem == "empty_file":
            source.write_bytes(b"")
        else:
            monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path / "missing-storage-root"))

        _conflict(http.post(endpoint, headers=_HEADERS), code, status)
        assert _attempts(engine) == before
        assert processor.call_count == expected_calls


def test_generation_status_db_failure_returns_503_without_mutating_task(engine, scenario, monkeypatch):
    url = _url(scenario)
    processor = Mock(side_effect=RuntimeError("模拟任务仍在执行"))
    with _client(processor) as http:
        _login(http, scenario[0])
        _authorize(http, url)
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        before = _attempts(engine)

        def fail_read(*_args, **_kwargs):
            raise sa.exc.SQLAlchemyError("模拟数据库暂时不可读")

        with monkeypatch.context() as patch:
            patch.setattr(generation_tasks, "read_status", fail_read)
            _conflict(http.get(url + "/generation"), "VIDEO_SERVICE_UNAVAILABLE", 503)

        assert _attempts(engine) == before
        current = http.get(url + "/generation").json()
        assert current["generation"]["progress"] == "processing"
        assert current["video_status"] == "draft"
    processor.assert_called_once()


def test_unverified_success_counts_wait_for_database_recovery(engine, scenario):
    def processor(request, *, engine, check_send):
        real = _persist_batch(engine, request)
        return generation_worker.GenerationSuccess(request.task_id, 40, real.chapter_count, 12)

    url = _url(scenario)
    with _client(processor) as http:
        _login(http, scenario[0])
        _authorize(http, url)
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        processing = http.get(url + "/generation").json()
        assert processing["video_status"] == "draft" and processing["generation"]["progress"] == "processing"
        assert generation_worker.recover_processing_tasks(engine) == 1
        assert http.get(url + "/generation").json()["video_status"] == "pending_review"


def test_invalid_recovery_timers_use_defaults_without_blocking_startup(engine, monkeypatch, caplog):
    monkeypatch.setenv("GENERATION_TASK_TIMEOUT_SECONDS", "99999999999999999999")
    monkeypatch.setenv("GENERATION_RECOVERY_INTERVAL_SECONDS", "not-an-interval")
    monkeypatch.setattr(generation_worker, "get_engine", lambda: engine)
    scan = Mock(return_value=0)
    monkeypatch.setattr(generation_worker, "recover_processing_tasks", scan)
    with _client() as http:
        assert http.get("/api/health").status_code == 200
    scan.assert_called_once_with(engine, timedelta(seconds=1800))
    assert "GENERATION_RECOVERY_INTERVAL_SECONDS" in caplog.text and "60 秒" in caplog.text
    assert "99999999999999999999" not in caplog.text and "not-an-interval" not in caplog.text


@pytest.mark.parametrize("enabled, complete", [(True, True), (False, True), (False, False)])
def test_startup_recovery_without_redispatch(engine, scenario, monkeypatch, enabled, complete):
    url = _url(scenario)

    def processor(request, *, engine, check_send):
        if complete:
            _persist_batch(engine, request)
        raise RuntimeError("模拟回报前进程中断")

    with _client(processor) as http:
        _login(http, scenario[0])
        _authorize(http, url)
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        interrupted = http.get(url + "/generation").json()
        assert interrupted["video_status"] == "draft" and interrupted["generation"]["progress"] == "processing"

    def stored_content():
        with engine.connect() as db:
            return [db.execute(sa.select(table)).all() for table in (models.subtitle_segments, models.chapters)]

    before = stored_content()
    assert [len(rows) for rows in before] == ([1, 1] if complete else [0, 0])
    if not complete:
        with engine.begin() as db:
            db.execute(_TASKS.update().values(started_at=datetime.now(UTC) - timedelta(hours=2)))
    dispatch = Mock()
    monkeypatch.setattr(generation_worker, "dispatch", dispatch)
    after_restart = Mock()
    with _client(after_restart if enabled else None) as http:
        _login(http, scenario[0])
        resumed = http.get(url + "/generation").json()
        assert resumed["generation"]["task_id"] == interrupted["generation"]["task_id"]
        if complete:
            assert resumed["generation"]["progress"] == "succeeded"
            assert resumed["video_status"] == "pending_review"
        else:
            assert resumed["generation"]["progress"] == "failed" and resumed["video_status"] == "draft"
            assert "生成超时" in resumed["generation"]["failure_reason"]
    assert stored_content() == before and len(_attempts(engine)) == 1
    dispatch.assert_not_called()
    after_restart.assert_not_called()


def test_startup_and_periodic_recovery_do_not_wait_for_aurabot(engine, scenario, tmp_path, monkeypatch):
    teacher, course_id, _, source = scenario
    second_video = add_video(engine, course_id, teacher.id)
    second_source = source.with_name(f"{second_video}.mp4")
    second_source.write_bytes(b"fixture-original")
    third_video = add_video(engine, course_id, teacher.id)
    third_source = source.with_name(f"{third_video}.mp4")
    third_source.write_bytes(b"fixture-original")

    with _client(lambda *_args, **_kwargs: "reconcile") as http:
        _login(http, teacher)
        for url in (_url(scenario), f"/api/courses/{course_id}/videos/{second_video}",
                    f"/api/courses/{course_id}/videos/{third_video}"):
            _authorize(http, url)
            assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
    with engine.begin() as db:
        db.execute(_TASKS.update().where(_TASKS.c.video_id != third_video).values(
            started_at=datetime.now(UTC) - timedelta(hours=2),
        ))

    path = tmp_path / "recovery-notification-bindings.json"
    path.write_text(json.dumps({str(teacher.id): "100000000001"}), encoding="utf-8")
    monkeypatch.setenv("AURABOT_ORIGIN", "http://127.0.0.1:3080")
    monkeypatch.setenv("AURABOT_TOKEN", "fixture-token")
    monkeypatch.setenv("AURABOT_QQ_BINDINGS_PATH", str(path))
    monkeypatch.setenv("GENERATION_RECOVERY_INTERVAL_SECONDS", "1")

    first_send_entered = Event()
    release_aura_bot = Event()
    third_recovered = Event()
    all_sent = Event()
    seen: list[str] = []

    def receive(request):
        seen.append(json.loads(request.content)["text"].split()[-1])
        if len(seen) == 1:
            statuses = {attempt.video_id: attempt.progress for attempt in _attempts(engine)}
            assert statuses == {scenario[2]: "failed", second_video: "failed", third_video: "processing"}
            first_send_entered.set()
            assert release_aura_bot.wait(10), "Startup and the next scan waited for AuraBot"
        if len(seen) == 3:
            all_sent.set()
        raise httpx.ReadTimeout("simulated AuraBot timeout", request=request)

    def track_recovery(*args, **kwargs):
        changed = scan(*args, **kwargs)
        if changed == 1:
            third_recovered.set()
        return changed

    scan = generation_worker.recover_processing_tasks
    monkeypatch.setattr(generation_worker, "recover_processing_tasks", track_recovery)
    transport = httpx.MockTransport(receive)
    monkeypatch.setattr(generation_notifications, "Client", partial(httpx.Client, transport=transport))

    with _client() as http:
        try:
            assert first_send_entered.wait(5)
            assert http.get("/api/health").status_code == 200
            with engine.begin() as db:
                db.execute(_TASKS.update().where(_TASKS.c.video_id == third_video).values(
                    started_at=datetime.now(UTC) - timedelta(hours=2),
                ))
            assert third_recovered.wait(5)
            assert len(seen) == 1
        finally:
            release_aura_bot.set()
        assert all_sent.wait(5)
    assert set(seen) == {str(attempt.task_id) for attempt in _attempts(engine)}
    assert all(attempt.progress == "failed" for attempt in _attempts(engine))


def test_recovery_times_out_only_at_the_deadline(engine, scenario, monkeypatch):
    processor = Mock(side_effect=RuntimeError("模拟回报中断"))
    url = _url(scenario)
    timeout = timedelta(minutes=30)
    with _client(processor) as http:
        _login(http, scenario[0])
        _authorize(http, url)
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        started_at = _attempts(engine)[0]["started_at"].replace(tzinfo=UTC)
        clock = started_at + timeout - timedelta(microseconds=1)

        class FrozenClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.astimezone(tz)

        monkeypatch.setattr(generation_worker, "datetime", FrozenClock)
        assert generation_worker.recover_processing_tasks(engine, timeout) == 0
        assert http.get(url + "/generation").json()["generation"]["progress"] == "processing"
        clock += timedelta(microseconds=1)
        assert generation_worker.recover_processing_tasks(engine, timeout) == 1
        result = http.get(url + "/generation").json()
        assert result["video_status"] == "draft"
        assert result["generation"]["progress"] == "failed"
        assert "生成超时" in result["generation"]["failure_reason"]
    processor.assert_called_once()


def test_post_asr_revocation_stops_external_send_and_marks_failure(engine, scenario):
    asr, llm = Mock(), Mock()

    def processor(request, *, engine, check_send):
        check_send(request, "asr", "audio")
        asr()
        processing_authorization.revoke_authorization(engine, request.course_id, request.video_id, scenario[0].id)
        check_send(request, "llm", "subtitle_text")
        llm()

    url = _url(scenario)
    with _client(processor) as http:
        _login(http, scenario[0])
        _authorize(http, url)
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        result = http.get(url + "/generation").json()
        assert result["video_status"] == "draft" and result["generation"]["progress"] == "failed"
        assert "已撤销" in result["generation"]["failure_reason"]
    asr.assert_called_once()
    llm.assert_not_called()
