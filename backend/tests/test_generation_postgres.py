"""真实 PostgreSQL 环境下的外发授权、生成任务与并发竞态回归测试（#11、#12、#26）。

复用 conftest.py 的 postgres_engine 夹具，仅在显式设置 TEST_POSTGRES_URL 时运行，
每个用例在独立临时 Schema 内建表并在结束后级联清理。
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError, OperationalError

from app import generation_runner, generation_tasks, generation_worker, models, processing_authorization as authorization
from app.video_generation import Chapter, DispatchStopped, GeneratedContent, SubtitleSegment
from tests.support import add_course, add_video

pytestmark = pytest.mark.postgres

_AUTH = models.external_processing_authorizations
_TASKS = models.generation_tasks
_SEGMENTS = models.subtitle_segments
_CHAPTERS = models.chapters
_VIDEOS = models.videos


def _full_scope(valid_until: datetime | None = None) -> authorization.AuthorizationInput:
    return authorization.AuthorizationInput(
        services=["asr", "llm"],
        data_categories=["audio", "subtitle_text"],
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


def test_pg_save_and_timeout_recovery_race_has_single_consistent_winner(postgres_engine, tmp_path, monkeypatch):
    """覆盖 ADV-03 ②组：_save 与 recover_processing_tasks 遵循 videos→generation_tasks 锁序互斥。"""
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))

    # 交错 A：超时判败先提交，随后迟到的 _save 必须被拒绝且不落任何内容。
    teacher_a, course_a, video_a, _ = _seed_video(postgres_engine, tmp_path)
    authorization.confirm_authorization(postgres_engine, course_a, video_a, teacher_a.id, _full_scope())
    req_a = generation_tasks.admit_generation(
        postgres_engine, course_a, video_a, retry=False, processor_ready=True,
    )
    assert generation_worker.recover_processing_tasks(postgres_engine, timedelta(0)) == 1
    with pytest.raises(DispatchStopped) as stopped:
        generation_runner._save(postgres_engine, req_a, _make_batch(req_a))
    assert stopped.value.action == "ignored"
    status_a = generation_tasks.read_status(postgres_engine, course_a, video_a)
    assert status_a.video_status == "draft" and status_a.generation.progress == "failed"
    assert _content_counts(postgres_engine, video_a) == (0, 0)

    # 交错 B：真并发 Barrier(2) 同时执行 _save 与 recover_processing_tasks，结果必为单一完整赢家。
    teacher_b, course_b, video_b, _ = _seed_video(postgres_engine, tmp_path)
    authorization.confirm_authorization(postgres_engine, course_b, video_b, teacher_b.id, _full_scope())
    req_b = generation_tasks.admit_generation(
        postgres_engine, course_b, video_b, retry=False, processor_ready=True,
    )
    barrier = Barrier(2)

    def run_save():
        barrier.wait(timeout=10)
        try:
            return generation_runner._save(postgres_engine, req_b, _make_batch(req_b))
        except DispatchStopped as exc:
            return exc.action

    def run_recover():
        barrier.wait(timeout=10)
        return generation_worker.recover_processing_tasks(postgres_engine, timedelta(0))

    with ThreadPoolExecutor(max_workers=2) as pool:
        save_future = pool.submit(run_save)
        recover_future = pool.submit(run_recover)
        save_result = save_future.result(timeout=15)
        recover_changed = recover_future.result(timeout=15)

    status_b = generation_tasks.read_status(postgres_engine, course_b, video_b)
    counts_b = _content_counts(postgres_engine, video_b)
    assert recover_changed == 1
    if isinstance(save_result, generation_worker.GenerationSuccess):
        assert status_b.generation.progress == "succeeded"
        assert status_b.video_status == "pending_review"
        assert counts_b == (1, 1)
    else:
        assert save_result == "ignored"
        assert status_b.generation.progress == "failed"
        assert status_b.video_status == "draft"
        assert counts_b == (0, 0)


def test_pg_recovery_rejects_mixed_batch_for_same_video(postgres_engine, tmp_path, monkeypatch):
    """覆盖 A-06：真实 PG 下同视频混入历史批次记录时拒绝推进待审核，到期判败。"""
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    teacher, course_id, video_id, _ = _seed_video(postgres_engine, tmp_path)
    auth_record = authorization.confirm_authorization(
        postgres_engine, course_id, video_id, teacher.id, _full_scope(),
    )
    now = datetime.now(UTC)
    old_task_id = uuid4()
    with postgres_engine.begin() as conn:
        conn.execute(_TASKS.insert().values(
            task_id=old_task_id, video_id=video_id, attempt_no=1, progress="failed",
            failure_reason="历史尝试失败。", authorization_id=auth_record.authorization_id,
            started_at=now, finished_at=now,
        ))
    current = generation_tasks.admit_generation(
        postgres_engine, course_id, video_id, retry=True, processor_ready=True,
    )
    with postgres_engine.begin() as conn:
        conn.execute(_VIDEOS.update().where(_VIDEOS.c.video_id == video_id).values(duration_seconds=Decimal("12")))
        common = dict(
            video_id=video_id, start_seconds=Decimal("0"), end_seconds=Decimal("12"), updated_at=now,
        )
        conn.execute(_SEGMENTS.insert().values(
            **common, segment_id=uuid4(), generation_task_id=old_task_id, sequence_no=2, text="历史残留字幕",
        ))
        conn.execute(_SEGMENTS.insert().values(
            **common, segment_id=uuid4(), generation_task_id=current.task_id, sequence_no=1, text="当前字幕",
        ))
        conn.execute(_CHAPTERS.insert().values(
            **common, chapter_id=uuid4(), generation_task_id=current.task_id, sequence_no=1,
            title="当前章节", summary="当前摘要",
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
