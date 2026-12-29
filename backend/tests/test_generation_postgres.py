"""真实 PostgreSQL 环境下的外发授权、生成任务与并发竞态回归测试（#11、#12、#26）。

复用 conftest.py 的 postgres_engine 夹具，仅在显式设置 TEST_POSTGRES_URL 时运行，
每个用例在独立临时 Schema 内建表并在结束后级联清理。
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Barrier, Event, get_ident
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError, OperationalError

from app import (
    auth_routes, content_review, generation_runner, generation_tasks, generation_worker,
    media_tools, models, processing_authorization as authorization, video_generation,
)
from app.main import create_app
from app.video_generation import Chapter, DispatchStopped, GeneratedContent, SubtitleSegment
from tests.support import add_course, add_video

pytestmark = pytest.mark.postgres

_ORIGIN = "http://127.0.0.1:5173"

_AUTH = models.external_processing_authorizations
_TASKS = models.generation_tasks
_SEGMENTS = models.subtitle_segments
_CHAPTERS = models.chapters
_VIDEOS = models.videos


def _full_scope(valid_until: datetime | None = None) -> authorization.AuthorizationInput:
    return authorization.AuthorizationInput(
        services=["asr", "llm"],
        data_categories=["audio", "subtitle_text"],
        recipients={"asr": "bailian", "llm": "tongji"},
        purpose=authorization.ProcessingPurpose.SUBTITLE_AND_CHAPTER_GENERATION,
        valid_until=valid_until.isoformat() if valid_until is not None else None,
    )


def _seed_video(engine, tmp_path):
    from tests.support import add_user

    teacher = add_user(engine, f"pg-gen-teacher-{uuid4().hex[:6]}", can_create_course=True)
    course_id = add_course(engine, teacher)
    video_id = add_video(engine, course_id, teacher.id)
    storage_key = f"{course_id}/{video_id}.mp4"
    source = tmp_path / storage_key
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"fixture-pg-original")
    return teacher, course_id, video_id, storage_key


def _make_batch(request: generation_tasks.GenerationRequest) -> GeneratedContent:
    return GeneratedContent(
        result_batch_id=request.task_id,
        video_id=request.video_id,
        duration_seconds=Decimal("12"),
        subtitle_segments=(
            SubtitleSegment(sequence_no=1, text="合成字幕", start_seconds=Decimal("0"), end_seconds=Decimal("5")),
        ),
        chapters=(
            Chapter(
                sequence_no=1, title="合成章节", summary="合成摘要",
                start_seconds=Decimal("0"), end_seconds=Decimal("12"),
            ),
        ),
    )


def _attempts(engine, video_id):
    with engine.connect() as conn:
        return conn.execute(
            sa.select(_TASKS).where(_TASKS.c.video_id == video_id).order_by(_TASKS.c.attempt_no)
        ).mappings().all()


def _content_counts(engine, video_id):
    with engine.connect() as conn:
        seg = conn.execute(
            sa.select(sa.func.count()).select_from(_SEGMENTS).where(_SEGMENTS.c.video_id == video_id)
        ).scalar_one()
        ch = conn.execute(
            sa.select(sa.func.count()).select_from(_CHAPTERS).where(_CHAPTERS.c.video_id == video_id)
        ).scalar_one()
        return seg, ch


def test_pg_authorization_constraints_and_concurrent_renewal(postgres_engine, tmp_path):
    """覆盖 0006 PG 原生 ARRAY/部分唯一索引约束、并发续签、续签回滚与旧任务授权隔离（ADV-05）。"""
    teacher, course_id, video_id, _ = _seed_video(postgres_engine, tmp_path)
    now = datetime.now(UTC)

    # 1. PostgreSQL 原生 ARRAY CHECK 约束拒绝非法 services / data_categories。
    for bad_services, bad_categories in ((["llm"], ["subtitle_text"]), (["asr"], ["invalid"])):
        with pytest.raises(IntegrityError):
            with postgres_engine.begin() as conn:
                conn.execute(_AUTH.insert().values(
                    authorization_id=uuid4(), video_id=video_id, confirmed_by=teacher.id, confirmed_at=now,
                    services=bad_services, data_categories=bad_categories,
                    purpose="subtitle_and_chapter_generation",
                ))

    # 2. 并发续签：videos FOR UPDATE 串行化，最终仅一条 revoked_at IS NULL，历史全保留。
    barrier = Barrier(2)

    def renew(hours: int):
        barrier.wait(timeout=10)
        return authorization.confirm_authorization(
            postgres_engine, course_id, video_id, teacher.id,
            _full_scope(valid_until=now + timedelta(hours=hours)),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_saved, second_saved = list(pool.map(renew, (1, 2)))

    assert first_saved.authorization_id != second_saved.authorization_id
    with postgres_engine.connect() as conn:
        rows = conn.execute(sa.select(_AUTH).where(_AUTH.c.video_id == video_id)).mappings().all()
    assert len(rows) == 2
    active = [row for row in rows if row["revoked_at"] is None]
    assert len(active) == 1
    current_auth_id = active[0]["authorization_id"]
    current_valid_until = active[0]["valid_until"]

    # 3. 部分唯一索引 uq_external_auth_unrevoked_video 作为兜底防线。
    with pytest.raises(IntegrityError):
        with postgres_engine.begin() as conn:
            conn.execute(_AUTH.insert().values(
                authorization_id=uuid4(), video_id=video_id, confirmed_by=teacher.id, confirmed_at=now,
                services=["asr", "llm"], data_categories=["audio", "subtitle_text"],
                purpose="subtitle_and_chapter_generation",
            ))

    # 4. 续签插入失败时整笔回滚，旧授权 revoked_at 与 valid_until 不变。
    def fail_auth_insert(_conn, _cursor, statement, _parameters, _context, _executemany):
        if "INSERT INTO external_processing_authorizations" in statement:
            raise OperationalError("simulated", {}, Exception("simulated insert failure"))

    sa.event.listen(postgres_engine, "before_cursor_execute", fail_auth_insert)
    try:
        with pytest.raises(OperationalError):
            authorization.confirm_authorization(
                postgres_engine, course_id, video_id, teacher.id,
                _full_scope(valid_until=now + timedelta(hours=5)),
            )
    finally:
        sa.event.remove(postgres_engine, "before_cursor_execute", fail_auth_insert)

    with postgres_engine.connect() as conn:
        still_active = conn.execute(
            sa.select(_AUTH).where(_AUTH.c.authorization_id == current_auth_id)
        ).mappings().one()
    assert still_active["revoked_at"] is None
    assert still_active["valid_until"] == current_valid_until

    # 5. 旧授权被续签替换后，旧任务按原 authorization_id 验权返回 AUTHORIZATION_MISSING。
    renewed = authorization.confirm_authorization(
        postgres_engine, course_id, video_id, teacher.id,
        _full_scope(valid_until=now + timedelta(hours=3)),
    )
    with pytest.raises(authorization.ProcessingAuthorizationError) as exc_missing:
        authorization.require_provider_authorization(postgres_engine, video_id, current_auth_id, "llm")
    assert exc_missing.value.code == "AUTHORIZATION_MISSING"

    # 6. 原授权自然到期后，按原 authorization_id 验权返回 AUTHORIZATION_EXPIRED。
    past = datetime.now(UTC) - timedelta(minutes=10)
    with postgres_engine.begin() as conn:
        conn.execute(_AUTH.update().where(_AUTH.c.authorization_id == renewed.authorization_id).values(
            confirmed_at=past - timedelta(hours=1), valid_until=past,
        ))
    with pytest.raises(authorization.ProcessingAuthorizationError) as exc_expired:
        authorization.require_provider_authorization(postgres_engine, video_id, renewed.authorization_id, "llm")
    assert exc_expired.value.code == "AUTHORIZATION_EXPIRED"


def test_pg_concurrent_first_generation_admits_single_attempt(postgres_engine, tmp_path, monkeypatch):
    """覆盖 A-03：真实 PG 并发首次生成仅受理一次，且部分唯一索引拒绝双 processing 任务。"""
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    teacher, course_id, video_id, _ = _seed_video(postgres_engine, tmp_path)
    auth_record = authorization.confirm_authorization(
        postgres_engine, course_id, video_id, teacher.id, _full_scope(),
    )
    barrier = Barrier(2)

    def start(_index: int):
        barrier.wait(timeout=10)
        try:
            return generation_tasks.admit_generation(
                postgres_engine, course_id, video_id, retry=False, processor_ready=True,
            )
        except generation_tasks.GenerationError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(start, (1, 2)))

    accepted = [item for item in results if isinstance(item, generation_tasks.GenerationRequest)]
    rejected = [item for item in results if not isinstance(item, generation_tasks.GenerationRequest)]
    assert len(accepted) == 1 and accepted[0].attempt_no == 1
    assert rejected == ["TASK_IN_PROGRESS"]
    assert len(_attempts(postgres_engine, video_id)) == 1

    with pytest.raises(IntegrityError):
        with postgres_engine.begin() as conn:
            conn.execute(_TASKS.insert().values(
                task_id=uuid4(), video_id=video_id, attempt_no=2, progress="processing",
                authorization_id=auth_record.authorization_id, started_at=datetime.now(UTC),
            ))


def test_pg_concurrent_retry_admits_single_attempt_and_repeat_failure(postgres_engine, tmp_path, monkeypatch):
    """覆盖 A-07：真实 PG 并发重试仅受理一次 attempt_no=2，再次失败保留历史且无半批写入。"""
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    teacher, course_id, video_id, _ = _seed_video(postgres_engine, tmp_path)
    initial_auth = authorization.confirm_authorization(
        postgres_engine, course_id, video_id, teacher.id, _full_scope(),
    )
    first = generation_tasks.admit_generation(
        postgres_engine, course_id, video_id, retry=False, processor_ready=True,
    )
    assert generation_worker.record_outcome(
        postgres_engine, first, generation_worker.GenerationFailure("首次失败。"),
    )
    renewed_auth = authorization.confirm_authorization(
        postgres_engine, course_id, video_id, teacher.id, _full_scope(),
    )
    barrier = Barrier(2)

    def retry(_index: int):
        barrier.wait(timeout=10)
        try:
            return generation_tasks.admit_generation(
                postgres_engine, course_id, video_id, retry=True, processor_ready=True,
            )
        except generation_tasks.GenerationError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(retry, (1, 2)))

    accepted = [item for item in results if isinstance(item, generation_tasks.GenerationRequest)]
    rejected = [item for item in results if not isinstance(item, generation_tasks.GenerationRequest)]
    assert len(accepted) == 1
    second = accepted[0]
    assert second.attempt_no == 2
    assert second.video_id == video_id
    assert second.authorization_id == renewed_auth.authorization_id
    assert rejected == ["TASK_IN_PROGRESS"]

    assert generation_worker.record_outcome(
        postgres_engine, second, generation_worker.GenerationFailure("语音识别超时，请重试。"),
    )
    status = generation_tasks.read_status(postgres_engine, course_id, video_id)
    assert status.video_status == "draft"
    assert status.generation is not None
    assert status.generation.task_id == second.task_id
    assert status.generation.attempt_no == 2
    assert status.generation.progress == "failed"
    assert status.generation.failure_reason == "语音识别超时，请重试。"
    assert _content_counts(postgres_engine, video_id) == (0, 0)
    history = _attempts(postgres_engine, video_id)
    assert [(row["attempt_no"], row["progress"], row["authorization_id"]) for row in history] == [
        (1, "failed", initial_auth.authorization_id),
        (2, "failed", renewed_auth.authorization_id),
    ]


def _wait_for_videos_row_lock(engine, *, timeout: float = 5.0) -> bool:
    """轮询 pg_stat_activity，确认另一事务已真实进入 videos FOR UPDATE 行锁等待。"""
    deadline = monotonic() + timeout
    query = sa.text(
        "SELECT 1 FROM pg_stat_activity "
        "WHERE datname = current_database() "
        "AND pid <> pg_backend_pid() "
        "AND wait_event_type = 'Lock' "
        "AND query ILIKE '%FROM videos%' "
        "AND query ILIKE '%FOR UPDATE%' "
        "LIMIT 1"
    )
    while monotonic() < deadline:
        with engine.connect() as conn:
            if conn.execute(query).scalar_one_or_none() == 1:
                return True
        sleep(0.02)
    return False


def test_pg_save_and_timeout_recovery_race_has_single_consistent_winner(postgres_engine, tmp_path, monkeypatch):
    """覆盖 ADV-03 ②组：双方向确定性行锁竞争，验证 videos→generation_tasks 锁序与双向赢家语义。"""
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))

    def run_deterministic_interleaving(*, holder: str):
        teacher, course_id, video_id, _ = _seed_video(postgres_engine, tmp_path)
        authorization.confirm_authorization(postgres_engine, course_id, video_id, teacher.id, _full_scope())
        request = generation_tasks.admit_generation(
            postgres_engine, course_id, video_id, retry=False, processor_ready=True,
        )
        batch = _make_batch(request)
        holder_tid: dict[str, int] = {}
        holder_locked = Event()
        release_holder = Event()
        interleaved = {"hit": False}

        def on_after_cursor_execute(_conn, _cursor, statement, _parameters, _context, _executemany):
            if (
                not interleaved["hit"]
                and holder_tid.get("id") == get_ident()
                and "FROM videos" in statement
                and "FOR UPDATE" in statement
            ):
                interleaved["hit"] = True
                holder_locked.set()
                assert release_holder.wait(timeout=10), "持锁线程未在超时内收到放行信号"

        def do_save(*, is_holder: bool):
            if is_holder:
                holder_tid["id"] = get_ident()
            else:
                assert holder_locked.wait(timeout=10), "持锁线程未进入 videos FOR UPDATE"
            try:
                return generation_runner._save(postgres_engine, request, batch)
            except DispatchStopped as exc:
                return exc.action

        def do_recover(*, is_holder: bool):
            if is_holder:
                holder_tid["id"] = get_ident()
            else:
                assert holder_locked.wait(timeout=10), "持锁线程未进入 videos FOR UPDATE"
            return generation_worker.recover_processing_tasks(postgres_engine, timedelta(0))

        sa.event.listen(postgres_engine, "after_cursor_execute", on_after_cursor_execute)
        observed_lock = False
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                if holder == "save":
                    f_save = pool.submit(do_save, is_holder=True)
                    f_recover = pool.submit(do_recover, is_holder=False)
                else:
                    f_recover = pool.submit(do_recover, is_holder=True)
                    f_save = pool.submit(do_save, is_holder=False)
                try:
                    assert holder_locked.wait(timeout=10), "持锁线程未在超时内锁定 videos"
                    observed_lock = _wait_for_videos_row_lock(postgres_engine, timeout=5.0)
                finally:
                    release_holder.set()
                save_result = f_save.result(timeout=15)
                recover_changed = f_recover.result(timeout=15)
        finally:
            holder_locked.set()
            release_holder.set()
            sa.event.remove(postgres_engine, "after_cursor_execute", on_after_cursor_execute)

        assert interleaved["hit"] is True
        assert observed_lock is True
        status = generation_tasks.read_status(postgres_engine, course_id, video_id)
        counts = _content_counts(postgres_engine, video_id)
        return save_result, recover_changed, status, counts

    # 确定性交错 1：_save 先持 videos FOR UPDATE 锁，recover 真实进入行锁等待；_save 提交后 recover 恢复成功。
    save_res_1, recover_1, status_1, counts_1 = run_deterministic_interleaving(holder="save")
    assert isinstance(save_res_1, generation_worker.GenerationSuccess)
    assert recover_1 == 1
    assert status_1.generation.progress == "succeeded"
    assert status_1.video_status == "pending_review"
    assert counts_1 == (1, 1)

    # 确定性交错 2：recover 先持 videos FOR UPDATE 锁判超时，_save 真实进入行锁等待；recover 提交后 _save 唤醒重查拒写。
    save_res_2, recover_2, status_2, counts_2 = run_deterministic_interleaving(holder="recover")
    assert recover_2 == 1
    assert save_res_2 == "ignored"
    assert status_2.generation.progress == "failed"
    assert status_2.video_status == "draft"
    assert counts_2 == (0, 0)


@pytest.mark.parametrize(("duration", "start", "end"), [
    (Decimal("1e-1000"), Decimal("0"), Decimal("1e-1000")),
    (Decimal("12"), Decimal("0"), Decimal("1e-1000")),
    (Decimal("12"), Decimal("12") - Decimal("1e-20"), Decimal("12")),
])
def test_pg_verify_batch_rejects_float_underflow_and_collapsed_ranges(
    postgres_engine, tmp_path, monkeypatch, duration, start, end,
):
    """覆盖 P2 #1：Numeric 浮点下溢或精度折叠区间不得推进至待审核，与 content_review 口径一致。"""
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    teacher, course_id, video_id, _ = _seed_video(postgres_engine, tmp_path)
    authorization.confirm_authorization(postgres_engine, course_id, video_id, teacher.id, _full_scope())
    current = generation_tasks.admit_generation(
        postgres_engine, course_id, video_id, retry=False, processor_ready=True,
    )
    now = datetime.now(UTC)
    with postgres_engine.begin() as conn:
        conn.execute(_VIDEOS.update().where(_VIDEOS.c.video_id == video_id).values(duration_seconds=duration))
        common = dict(
            video_id=video_id, generation_task_id=current.task_id, sequence_no=1,
            start_seconds=start, end_seconds=end, updated_at=now,
        )
        conn.execute(_SEGMENTS.insert().values(**common, segment_id=uuid4(), text="合成字幕"))
        conn.execute(_CHAPTERS.insert().values(**common, chapter_id=uuid4(), title="合成章节", summary="合成摘要"))

    assert not generation_worker.record_outcome(
        postgres_engine, current, generation_worker.GenerationSuccess(current.task_id, 1, 1, float(duration)),
    )
    assert generation_worker.recover_processing_tasks(postgres_engine, timedelta(seconds=60)) == 0
    pending = generation_tasks.read_status(postgres_engine, course_id, video_id)
    assert pending.generation.progress == "processing" and pending.video_status == "draft"

    assert generation_worker.recover_processing_tasks(postgres_engine, timedelta(0)) == 1
    failed = generation_tasks.read_status(postgres_engine, course_id, video_id)
    assert failed.generation.progress == "failed" and failed.video_status == "draft"
    assert failed.generation.failure_reason and failed.generation.finished_at is not None


def _review_client(postgres_engine, actor, monkeypatch) -> TestClient:
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: postgres_engine)
    monkeypatch.setattr(
        auth_routes,
        "require_authenticated_session",
        lambda _token: auth_routes.AuthenticatedSession(actor, postgres_engine),
    )
    return TestClient(create_app(), base_url=_ORIGIN, headers={"Origin": _ORIGIN})


@pytest.mark.parametrize(("target", "start", "end"), [
    ("subtitle", Decimal("1e-1000"), Decimal("5")),
    ("chapter", Decimal("1e-1000"), Decimal("12")),
])
def test_pg_verify_batch_rejects_underflow_start_by_table(
    postgres_engine, tmp_path, monkeypatch, target, start, end,
):
    """覆盖 #112：单表字幕或章节极小正起点下溢为 0.0 时，生成端须拒收且不推进至待审核。"""
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    teacher, course_id, video_id, _ = _seed_video(postgres_engine, tmp_path)
    authorization.confirm_authorization(postgres_engine, course_id, video_id, teacher.id, _full_scope())
    current = generation_tasks.admit_generation(
        postgres_engine, course_id, video_id, retry=False, processor_ready=True,
    )
    now = datetime.now(UTC)
    seg_start, seg_end = (start, end) if target == "subtitle" else (Decimal("0"), Decimal("5"))
    chap_start, chap_end = (start, end) if target == "chapter" else (Decimal("0"), Decimal("12"))
    with postgres_engine.begin() as conn:
        conn.execute(_VIDEOS.update().where(_VIDEOS.c.video_id == video_id).values(duration_seconds=Decimal("12")))
        conn.execute(_SEGMENTS.insert().values(
            segment_id=uuid4(), video_id=video_id, generation_task_id=current.task_id, sequence_no=1,
            text="合成字幕", start_seconds=seg_start, end_seconds=seg_end, updated_at=now,
        ))
        conn.execute(_CHAPTERS.insert().values(
            chapter_id=uuid4(), video_id=video_id, generation_task_id=current.task_id, sequence_no=1,
            title="合成章节", summary="合成摘要", start_seconds=chap_start, end_seconds=chap_end, updated_at=now,
        ))

    assert content_review._conflict_range_floats(start, end) is None
    assert not generation_worker.record_outcome(
        postgres_engine, current, generation_worker.GenerationSuccess(current.task_id, 1, 1, 12.0),
    )
    assert generation_worker.recover_processing_tasks(postgres_engine, timedelta(seconds=60)) == 0
    pending = generation_tasks.read_status(postgres_engine, course_id, video_id)
    assert pending.generation.progress == "processing" and pending.video_status == "draft"

    assert generation_worker.recover_processing_tasks(postgres_engine, timedelta(0)) == 1
    failed = generation_tasks.read_status(postgres_engine, course_id, video_id)
    assert failed.generation.progress == "failed" and failed.video_status == "draft"
    assert failed.generation.failure_reason and failed.generation.finished_at is not None
    with _review_client(postgres_engine, teacher, monkeypatch) as client:
        review = client.get(f"/api/courses/{course_id}/videos/{video_id}/review")
        assert review.status_code == 409
        assert review.json() == {"detail": {"code": "CONTENT_NOT_READY"}}


@pytest.mark.parametrize("start", [Decimal("0"), Decimal("0.001"), Decimal("1.001")])
def test_pg_verify_batch_and_review_accept_valid_starts(postgres_engine, tmp_path, monkeypatch, start):
    """覆盖 #112：正常起点 0、0.001、1.001 秒均通过生成端校验并在审核读稿中原样返回。"""
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    teacher, course_id, video_id, _ = _seed_video(postgres_engine, tmp_path)
    authorization.confirm_authorization(postgres_engine, course_id, video_id, teacher.id, _full_scope())
    current = generation_tasks.admit_generation(
        postgres_engine, course_id, video_id, retry=False, processor_ready=True,
    )
    now = datetime.now(UTC)
    with postgres_engine.begin() as conn:
        conn.execute(_VIDEOS.update().where(_VIDEOS.c.video_id == video_id).values(duration_seconds=Decimal("12")))
        conn.execute(_SEGMENTS.insert().values(
            segment_id=uuid4(), video_id=video_id, generation_task_id=current.task_id, sequence_no=1,
            text="合成字幕", start_seconds=start, end_seconds=Decimal("5"), updated_at=now,
        ))
        conn.execute(_CHAPTERS.insert().values(
            chapter_id=uuid4(), video_id=video_id, generation_task_id=current.task_id, sequence_no=1,
            title="合成章节", summary="合成摘要", start_seconds=start, end_seconds=Decimal("12"), updated_at=now,
        ))

    assert generation_worker.record_outcome(
        postgres_engine, current, generation_worker.GenerationSuccess(current.task_id, 1, 1, 12.0),
    )
    status = generation_tasks.read_status(postgres_engine, course_id, video_id)
    assert status.generation.progress == "succeeded" and status.video_status == "pending_review"
    with _review_client(postgres_engine, teacher, monkeypatch) as client:
        review = client.get(f"/api/courses/{course_id}/videos/{video_id}/review")
        assert review.status_code == 200
        assert review.headers["cache-control"] == "no-store"
        body = review.json()
        assert body["subtitle_segments"]["items"][0]["start_seconds"] == float(start)
        assert body["subtitle_segments"]["items"][0]["end_seconds"] == 5.0
        assert body["chapters"]["items"][0]["start_seconds"] == float(start)
        assert body["chapters"]["items"][0]["end_seconds"] == 12.0


def test_pg_adjacent_1ms_subtitles_round_trip_without_folding(postgres_engine, tmp_path, monkeypatch):
    """覆盖 #112 / C-01：相邻 1 ms 片段经生成入库与审核读稿均无精度折叠。"""
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    teacher, course_id, video_id, _ = _seed_video(postgres_engine, tmp_path)
    authorization.confirm_authorization(postgres_engine, course_id, video_id, teacher.id, _full_scope())
    current = generation_tasks.admit_generation(
        postgres_engine, course_id, video_id, retry=False, processor_ready=True,
    )

    def extract(_original, output):
        output.write_bytes(b"audio")
        return media_tools.AudioTiming(Decimal("12"), Decimal("0"))

    class AdjacentASR:
        def transcribe(self, _audio):
            return [
                {"text": "第一句", "start_seconds": 1.001, "end_seconds": 1.002},
                {"text": "第二句", "start_seconds": 1.002, "end_seconds": 2.0},
            ]

    class AdjacentLLM:
        def generate_chapters(self, _lines):
            return [{"title": "相邻毫秒章节", "summary": "合成摘要", "first_sequence_no": 1, "last_sequence_no": 2}]

    monkeypatch.setattr(video_generation, "extract_audio", extract)
    outcome = generation_runner.run_generation(current, engine=postgres_engine, asr=AdjacentASR(), llm=AdjacentLLM())
    assert outcome == generation_worker.GenerationSuccess(current.task_id, 2, 1, 12.0)
    assert generation_worker.record_outcome(postgres_engine, current, outcome)

    with postgres_engine.connect() as conn:
        segs = conn.execute(
            sa.select(_SEGMENTS.c.sequence_no, _SEGMENTS.c.start_seconds, _SEGMENTS.c.end_seconds)
            .where(_SEGMENTS.c.video_id == video_id)
            .order_by(_SEGMENTS.c.sequence_no)
        ).all()
        chaps = conn.execute(
            sa.select(_CHAPTERS.c.sequence_no, _CHAPTERS.c.start_seconds, _CHAPTERS.c.end_seconds)
            .where(_CHAPTERS.c.video_id == video_id)
            .order_by(_CHAPTERS.c.sequence_no)
        ).all()
    assert segs == [
        (1, Decimal("1.001"), Decimal("1.002")),
        (2, Decimal("1.002"), Decimal("2")),
    ]
    assert chaps == [(1, Decimal("1.001"), Decimal("2"))]

    with _review_client(postgres_engine, teacher, monkeypatch) as client:
        review = client.get(f"/api/courses/{course_id}/videos/{video_id}/review")
        assert review.status_code == 200
        body = review.json()
        assert [
            (item["sequence_no"], item["start_seconds"], item["end_seconds"])
            for item in body["subtitle_segments"]["items"]
        ] == [(1, 1.001, 1.002), (2, 1.002, 2.0)]
        assert [
            (item["sequence_no"], item["start_seconds"], item["end_seconds"])
            for item in body["chapters"]["items"]
        ] == [(1, 1.001, 2.0)]


@pytest.mark.parametrize("case", ["mixed_subtitle", "mixed_chapter", "unicode_blank_segment", "unicode_blank_chapter"])
def test_pg_recovery_rejects_mixed_batch_and_unicode_blank_for_same_video(
    postgres_engine, tmp_path, monkeypatch, case,
):
    """覆盖 A-06：真实 PG 下字幕/章节单表混批及穿透 CHECK 的纯 Unicode 空白均拒绝推进待审核。"""
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    teacher, course_id, video_id, _ = _seed_video(postgres_engine, tmp_path)
    auth_record = authorization.confirm_authorization(
        postgres_engine, course_id, video_id, teacher.id, _full_scope(),
    )
    now = datetime.now(UTC)
    old_task_id = uuid4()
    if case in ("mixed_subtitle", "mixed_chapter"):
        with postgres_engine.begin() as conn:
            conn.execute(_TASKS.insert().values(
                task_id=old_task_id, video_id=video_id, attempt_no=1, progress="failed",
                failure_reason="历史尝试失败。", authorization_id=auth_record.authorization_id,
                started_at=now, finished_at=now,
            ))
        current = generation_tasks.admit_generation(
            postgres_engine, course_id, video_id, retry=True, processor_ready=True,
        )
    else:
        current = generation_tasks.admit_generation(
            postgres_engine, course_id, video_id, retry=False, processor_ready=True,
        )
    with postgres_engine.begin() as conn:
        conn.execute(_VIDEOS.update().where(_VIDEOS.c.video_id == video_id).values(duration_seconds=Decimal("12")))
        common = dict(
            video_id=video_id, start_seconds=Decimal("0"), end_seconds=Decimal("12"), updated_at=now,
        )
        if case == "mixed_subtitle":
            conn.execute(_SEGMENTS.insert().values(
                **common, segment_id=uuid4(), generation_task_id=old_task_id, sequence_no=2, text="历史残留字幕",
            ))
        if case == "mixed_chapter":
            conn.execute(_CHAPTERS.insert().values(
                **common, chapter_id=uuid4(), generation_task_id=old_task_id, sequence_no=2,
                title="历史残留章节", summary="历史残留摘要",
            ))
        conn.execute(_SEGMENTS.insert().values(
            **common, segment_id=uuid4(), generation_task_id=current.task_id, sequence_no=1,
            text="\u3000\u00a0\t\n" if case == "unicode_blank_segment" else "当前字幕",
        ))
        conn.execute(_CHAPTERS.insert().values(
            **common, chapter_id=uuid4(), generation_task_id=current.task_id, sequence_no=1,
            title="\u3000\u00a0\t\n" if case == "unicode_blank_chapter" else "当前章节",
            summary="\u3000\u00a0\t\n" if case == "unicode_blank_chapter" else "当前摘要",
        ))

    assert not generation_worker.record_outcome(
        postgres_engine, current, generation_worker.GenerationSuccess(current.task_id, 1, 1, 12),
    )
    assert generation_worker.recover_processing_tasks(postgres_engine, timedelta(seconds=60)) == 0
    pending = generation_tasks.read_status(postgres_engine, course_id, video_id)
    assert pending.generation.progress == "processing" and pending.video_status == "draft"

    assert generation_worker.recover_processing_tasks(postgres_engine, timedelta(0)) == 1
    failed = generation_tasks.read_status(postgres_engine, course_id, video_id)
    assert failed.generation.progress == "failed" and failed.video_status == "draft"
    assert failed.generation.failure_reason and failed.generation.finished_at is not None
    assert not generation_worker.record_outcome(
        postgres_engine, current, generation_worker.GenerationSuccess(current.task_id, 1, 1, 12),
    )
    assert not generation_worker.record_outcome(
        postgres_engine, current, generation_worker.GenerationFailure("迟到失败回报"),
    )
