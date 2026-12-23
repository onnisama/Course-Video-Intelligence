"""#86 在 A 的受理事务提交后处理一次生成尝试。任务进度和视频状态始终由 A 更新。"""

from datetime import UTC, datetime
import logging
from threading import Lock
from uuid import UUID, uuid4
from weakref import WeakKeyDictionary

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app import generation_tasks, models, processing_authorization as authorization
from app.generation_tasks import GenerationRequest
from app.generation_worker import CheckSend, DispatchAction, GenerationFailure, GenerationOutcome, GenerationSuccess
from app.video_generation import (
    ChapterGenerator, DispatchStopped, GeneratedContent, GenerationError,
    SpeechRecognizer, authorization_failure, generate_content,
)

_LOGGER = logging.getLogger(__name__)
_active: set[UUID] = set()
_active_lock = Lock()
# 覆盖 A 确认前的空窗，只记任务 ID 和处理指示，不缓存媒体、生成内容或异常。
_awaiting: WeakKeyDictionary[Engine, dict[UUID, DispatchAction]] = WeakKeyDictionary()


def _check(db: Connection, request: GenerationRequest, *, lock: bool = False) -> None:
    """写入前按任务模块的顺序锁定视频、最新尝试，禁止迟到的结果覆盖已有内容。"""
    v = models.videos.c
    video = sa.select(v.video_id, v.duration_seconds).where(
        v.video_id == request.video_id, v.course_id == request.course_id,
        v.storage_key == request.storage_key, v.video_status == "draft",
    )
    latest = generation_tasks.latest_attempt(request.video_id)
    if lock:
        video, latest = video.with_for_update(), latest.with_for_update()
    if db.scalar(video) is None:
        raise DispatchStopped("ignored")
    task = db.execute(latest).one_or_none()
    if task is None or (
        task.task_id != request.task_id or task.attempt_no != request.attempt_no
        or task.authorization_id != request.authorization_id or task.progress != "processing"
    ):
        raise DispatchStopped("ignored")

    for table in (models.subtitle_segments, models.chapters):
        if db.scalar(sa.select(sa.exists().where(table.c.video_id == request.video_id))):
            raise DispatchStopped("reconcile")


def _save(engine: Engine, request: GenerationRequest, batch: GeneratedContent) -> GenerationSuccess:
    """事务提交后才回报。写入出错可回滚，提交时断连则须交由任务模块核对。"""
    with engine.begin() as db:
        _check(db, request, lock=True)
        try:
            result = _write(db, request, batch)
        except sa.exc.SQLAlchemyError:
            raise GenerationError("storage", "生成结果保存失败，请使用原视频重试。") from None
    return result


def _write(db: Connection, request: GenerationRequest, batch: GeneratedContent) -> GenerationSuccess:
    v = models.videos.c
    if batch.result_batch_id != request.task_id or batch.video_id != request.video_id:
        raise GenerationError("storage", "生成批次与当前任务不一致。")
    duration = db.scalar(models.videos.update().where(v.video_id == request.video_id).values(
        duration_seconds=batch.duration_seconds,
    ).returning(v.duration_seconds))
    if duration != batch.duration_seconds or not duration.is_finite() or duration <= 0:
        raise GenerationError("storage", "视频时长写入不一致，请检查后重试。")
    for items in (batch.subtitle_segments, batch.chapters):
        if not items or any(not 0 <= item.start_seconds < item.end_seconds <= duration for item in items):
            raise GenerationError("validation", "字幕或章节不完整，或时间范围超出视频时长。")

    common = dict(
        video_id=request.video_id, generation_task_id=request.task_id,
        confirmation="pending", version=1, updated_at=datetime.now(UTC),
    )
    db.execute(models.subtitle_segments.insert(), [
        dict(common, segment_id=uuid4(), sequence_no=s.sequence_no, text=s.text,
             start_seconds=s.start_seconds, end_seconds=s.end_seconds)
        for s in batch.subtitle_segments
    ])
    db.execute(models.chapters.insert(), [
        dict(common, chapter_id=uuid4(), sequence_no=c.sequence_no, title=c.title, summary=c.summary,
             start_seconds=c.start_seconds, end_seconds=c.end_seconds)
        for c in batch.chapters
    ])

    def count(table: sa.Table) -> int:
        return db.execute(sa.select(sa.func.count()).select_from(table).where(
            table.c.video_id == request.video_id, table.c.generation_task_id == request.task_id,
        )).scalar_one()

    segments, chapters = count(models.subtitle_segments), count(models.chapters)
    if (segments, chapters) != (len(batch.subtitle_segments), len(batch.chapters)):
        raise GenerationError("storage", "生成结果未完整保存，请使用原视频重试。")
    return GenerationSuccess(request.task_id, segments, chapters, float(duration))


def _forget_finished(db: Connection, tasks: sa.Table, awaiting: dict[UUID, DispatchAction]) -> None:
    """只清理快照中已结束的尝试，避免误删当前查询期间新登记的任务。"""
    with _active_lock:
        previous = set(awaiting)
    if previous:
        previous.difference_update(db.scalars(sa.select(tasks.c.task_id).where(
            tasks.c.task_id.in_(previous), tasks.c.progress == "processing",
        )))
        with _active_lock:
            for task_id in previous:
                awaiting.pop(task_id, None)


def run_generation(
    request: GenerationRequest, *, engine: Engine, asr: SpeechRecognizer, llm: ChapterGenerator,
    check_send: CheckSend | None = None,
) -> GenerationOutcome:
    """只处理已受理的当前尝试。ignored 不回报，reconcile 由任务模块核对批次。"""
    with _active_lock:
        if request.task_id in _active:
            return "ignored"
        awaiting = _awaiting.setdefault(engine, {})
        _active.add(request.task_id)
    pending: DispatchAction | None = None
    try:
        with engine.connect() as db:
            _forget_finished(db, models.generation_tasks, awaiting)
            _check(db, request)
            with _active_lock:
                if request.task_id in awaiting:
                    return awaiting[request.task_id]
            # 确认授权仍覆盖整个生成流程，绝不能把旧任务改绑到续签后的授权。
            try:
                current = authorization.require_generation_authorization(db, request.course_id, request.video_id)
                if current != request.authorization_id:
                    raise authorization.ProcessingAuthorizationError(409, "AUTHORIZATION_MISSING")
            except authorization.ProcessingAuthorizationError as exc:
                raise authorization_failure(exc) from None

        def verify(job: GenerationRequest, service: authorization.Service, category: authorization.DataCategory) -> None:
            try:
                with engine.connect() as db:
                    _check(db, job)
            except sa.exc.SQLAlchemyError:
                raise DispatchStopped("reconcile") from None
            if check_send is not None:
                try:
                    return check_send(job, service, category)
                except generation_tasks.GenerationError:
                    raise DispatchStopped("ignored") from None
            authorization.require_provider_authorization(engine, job.video_id, job.authorization_id, service)

        # 开始处理后若中断，在 A 核对前禁止重新生成。成功提交后由数据库中的批次防重。
        pending = "reconcile"
        batch = generate_content(request, check_send=verify, asr=asr, llm=llm)
        result = _save(engine, request, batch)
        pending = None
        return result
    except DispatchStopped as stopped:
        if stopped.action == "ignored":
            pending = None
        return stopped.action
    except GenerationError as failure:
        pending = "ignored"
        return GenerationFailure(failure.failure_reason)
    except sa.exc.SQLAlchemyError:
        # 当前批次不可读，或事务提交时断连。不能把已保存的结果标为失败。
        _LOGGER.warning("生成任务 %s 的存储状态待核对", request.task_id)
        return "reconcile"
    finally:
        with _active_lock:
            if pending is not None:
                awaiting[request.task_id] = pending
            _active.remove(request.task_id)
