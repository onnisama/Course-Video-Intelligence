"""#11、#12 与 #86 的任务受理、进度及回报回归。"""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa

from app import auth, auth_routes, courses, generation_tasks, generation_worker, models, permissions, processing_authorization
from app.main import create_app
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
def scenario(engine, monkeypatch, tmp_path):
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    monkeypatch.setattr(generation_worker, "get_engine", lambda: engine)
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    # 复刻 #86 已约定的只读批次字段，不给正式数据库增加媒体处理表。
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE videos ADD COLUMN duration_seconds FLOAT")
        columns = "generation_task_id CHAR(32), video_id CHAR(32), start_seconds FLOAT, end_seconds FLOAT"
        conn.exec_driver_sql(f"CREATE TABLE subtitle_segments ({columns}, text TEXT)")
        conn.exec_driver_sql(f"CREATE TABLE chapters ({columns}, title TEXT, summary TEXT)")

    teacher = auth.create_account(engine, "generation-teacher", _PASSWORD)
    permissions.grant_course_creation_permission(engine, teacher.id)
    course_id = add_course(engine, teacher)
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
        conn.execute(sa.text("UPDATE videos SET duration_seconds=12 WHERE video_id=:video"), {
            "video": request.video_id.hex,
        })
        for table, values in (
            ("subtitle_segments", {"text": "合成字幕"}),
            ("chapters", {"title": "合成章节", "summary": summary}),
        ):
            fields = ", ".join(values)
            placeholders = ", ".join(f":{field}" for field in values)
            conn.execute(sa.text(
                f"INSERT INTO {table} (generation_task_id, video_id, start_seconds, end_seconds, {fields})"
                f" VALUES (:task, :video, 0, :end, {placeholders})"
            ), {"task": request.task_id.hex, "video": request.video_id.hex, "end": end, **values})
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
                           summary="" if batch == "missing_summary" else "合成摘要")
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
