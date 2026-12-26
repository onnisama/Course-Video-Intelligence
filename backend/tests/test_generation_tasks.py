"""#11、#12 与 #86 的任务受理、进度及回报回归。"""

from datetime import UTC, datetime, timedelta
from functools import partial
import json
from shutil import which
from unittest.mock import Mock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import httpx
import pytest
import sqlalchemy as sa

from app import auth, auth_routes, courses, generation_tasks, generation_worker, models, permissions, processing_authorization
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
    "purpose": "subtitle_and_chapter_generation",
}
_TASKS = models.generation_tasks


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


def _persist_batch(engine, request, *, end=12, summary="合成摘要"):
    with engine.begin() as conn:
        conn.execute(models.videos.update().where(models.videos.c.video_id == request.video_id).values(
            duration_seconds=12,
        ))
        common = dict(
            generation_task_id=request.task_id, video_id=request.video_id, sequence_no=1,
            start_seconds=0, end_seconds=end, updated_at=datetime.now(UTC),
        )
        conn.execute(models.subtitle_segments.insert().values(**common, segment_id=uuid4(), text="合成字幕"))
        conn.execute(models.chapters.insert().values(**common, chapter_id=uuid4(), title="合成章节", summary=summary))
    return generation_worker.GenerationSuccess(request.task_id, 1, 1, 12)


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
    "renew", "changed_recipient", "limited",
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
        "during_audio": 0, "after_asr": 0, "renew": 0, "changed_recipient": 0,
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
        assistant = auth.create_account(engine, "generation-assistant", _PASSWORD)
        courses.grant_course_role(engine, course_id, assistant.id, courses.CourseRole.TA, teacher.id)
        _login(http, assistant)
        _conflict(http.get(url + "/generation"), "FORBIDDEN", 403)
        _conflict(http.post(url + "/generation", headers=_HEADERS), "FORBIDDEN", 403)
        _conflict(http.post(url + "/generation/retry", headers=_HEADERS), "FORBIDDEN", 403)
        _login(http, teacher)
        _conflict(http.post(url + "/generation", headers={"Origin": "https://other.example"}), "ORIGIN_FORBIDDEN", 403)
        other_course = add_course(engine, teacher)
        wrong_video = f"/api/courses/{other_course}/videos/{video_id}/generation"
        _conflict(http.get(wrong_video), "VIDEO_NOT_FOUND", 404)
        _conflict(http.post(wrong_video, headers=_HEADERS), "VIDEO_NOT_FOUND", 404)
    assert not _attempts(engine)


@pytest.mark.parametrize("batch, result", [
    ("complete", "succeeded"), ("bad_end", "failed"), ("missing_summary", "failed"), ("missing", "failed"),
])
def test_recovery_validates_database_batch_and_never_dispatches(engine, scenario, batch, result):
    url = _url(scenario)
    processor = Mock(side_effect=RuntimeError("模拟回报丢失"))
    with _client(processor) as http:
        _login(http, scenario[0])
        _authorize(http, url)
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        request = processor.call_args.args[0]
        if batch != "missing":
            _persist_batch(engine, request, end=13 if batch == "bad_end" else 12,
                           summary="\t" if batch == "missing_summary" else "合成摘要")
        assert generation_worker.recover_processing_tasks(engine, timedelta(0)) == 1
        assert generation_worker.recover_processing_tasks(engine, timedelta(0)) == 0
        status = http.get(url + "/generation").json()
        assert status["generation"]["progress"] == result
        assert status["video_status"] == ("pending_review" if result == "succeeded" else "draft")
        assert not generation_worker.record_outcome(engine, request, generation_worker.GenerationFailure("迟到回报"))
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


def test_startup_recovery_publishes_complete_batch_to_review_without_redispatch(engine, scenario):
    url = _url(scenario)

    def processor(request, *, engine, check_send):
        _persist_batch(engine, request)
        raise RuntimeError("模拟提交批次后进程中断")

    with _client(processor) as http:
        _login(http, scenario[0])
        _authorize(http, url)
        assert http.post(url + "/generation", headers=_HEADERS).status_code == 202
        assert http.get(url + "/generation").json()["video_status"] == "draft"

    after_restart = Mock()
    with _client(after_restart) as http:
        _login(http, scenario[0])
        resumed = http.get(url + "/generation").json()
        assert resumed["generation"]["progress"] == "succeeded"
        assert resumed["video_status"] == "pending_review"
    after_restart.assert_not_called()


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
