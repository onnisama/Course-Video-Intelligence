"""进程内生成交接、结果核对和回报丢失恢复。"""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import partial
import logging
from math import isfinite
from typing import Literal, Protocol
from uuid import UUID

from fastapi import FastAPI
import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine, RowMapping
from sqlalchemy.exc import SQLAlchemyError

from app import generation_tasks, models, processing_authorization
from app.database import load_settings
from app.engine import EngineUnavailable, get_engine
from app.generation_notifications import AuraBotNotifier, GenerationResult
from app.generation_tasks import GenerationRequest

_LOG = logging.getLogger(__name__)
_TASKS = models.generation_tasks
_VIDEOS = models.videos
_SEND_CATEGORIES = {"asr": "audio", "llm": "subtitle_text"}
_AUTHORIZATION_FAILURES = {
    "AUTHORIZATION_MISSING": "外发授权缺失或已撤销，请重新确认后重试。",
    "AUTHORIZATION_EXPIRED": "外发授权已过期，请重新确认后重试。",
    "AUTHORIZATION_SCOPE_INSUFFICIENT": "外发授权未覆盖本次处理，请核对授权范围后重试。",
}
_RECOVERY_INTERVAL = 60
_RECOVERY_NOTIFICATION_QUEUE_SIZE = 256
_GENERATION_TIMEOUT_SECONDS = 1800
_GENERATION_TIMEOUT = timedelta(seconds=_GENERATION_TIMEOUT_SECONDS)
_CHAPTER_TITLE_MAX_LENGTH = 200
_CHAPTER_SUMMARY_MAX_LENGTH = 2000


@dataclass(frozen=True)
class GenerationSuccess:
    result_batch_id: UUID
    subtitle_segment_count: int
    chapter_count: int
    duration_seconds: float


@dataclass(frozen=True)
class GenerationFailure:
    # 仅使用处理器按固定类别生成的说明，不传入第三方响应或异常原文。
    failure_reason: str


CheckSend = Callable[[GenerationRequest, processing_authorization.Service, processing_authorization.DataCategory], None]
# 重复或过期的派发直接结束，提交结果不确定的批次留给恢复任务核对。
type DispatchAction = Literal["ignored", "reconcile"]
type GenerationOutcome = GenerationSuccess | GenerationFailure | DispatchAction


class GenerationProcessor(Protocol):
    def __call__(
        self, request: GenerationRequest, *, engine: Engine, check_send: CheckSend,
    ) -> GenerationOutcome: ...


def _lock_current(connection: Connection, video_id: UUID, task_id: UUID) -> RowMapping | None:
    video = generation_tasks.locked_video(connection, video_id)
    if video is None or video["video_status"] != "draft":
        return None
    task = connection.execute(generation_tasks.latest_attempt(video_id).with_for_update()).mappings().one_or_none()
    if task is None or task["task_id"] != task_id or task["progress"] != "processing":
        return None
    return task


def _as_decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return Decimal(0) if value == 0 else value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not isfinite(value):
            return None
        result = Decimal(str(value))
        return Decimal(0) if result == 0 else result
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        return None
    return Decimal(0) if result == 0 else result


def _as_json_float(value: Decimal) -> float | None:
    if not value.is_finite():
        return None
    try:
        projected = float(value)
    except OverflowError:
        return None
    if not isfinite(projected):
        return None
    return 0.0 if projected == 0 else projected


def _valid_text(value: object, max_length: int | None = None) -> bool:
    if not isinstance(value, str) or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    trimmed = value.strip()
    return bool(trimmed) and (max_length is None or len(trimmed) <= max_length)


def _verify_batch(connection: Connection, video_id: UUID, task_id: UUID) -> GenerationSuccess | None:
    raw_duration = connection.execute(
        sa.select(_VIDEOS.c.duration_seconds).where(_VIDEOS.c.video_id == video_id)
    ).scalar_one()
    duration = _as_decimal(raw_duration)
    duration_f = _as_json_float(duration) if duration is not None else None
    if duration is None or not duration.is_finite() or duration <= 0 or duration_f is None or duration_f <= 0:
        return None
    counts = []
    checks = (
        (models.subtitle_segments, (("text", None),)),
        (models.chapters, (("title", _CHAPTER_TITLE_MAX_LENGTH), ("summary", _CHAPTER_SUMMARY_MAX_LENGTH))),
    )
    for table, rules in checks:
        rows = connection.execute(sa.select(
            table.c.video_id, table.c.generation_task_id, table.c.start_seconds, table.c.end_seconds,
            *(table.c[field] for field, _ in rules),
        ).where(sa.or_(table.c.generation_task_id == task_id, table.c.video_id == video_id))).mappings()
        count = 0
        for row in rows:
            start = _as_decimal(row["start_seconds"])
            end = _as_decimal(row["end_seconds"])
            start_f = _as_json_float(start) if start is not None else None
            end_f = _as_json_float(end) if end is not None else None
            if (
                row["video_id"] != video_id
                or row["generation_task_id"] != task_id
                or start is None or end is None
                or not start.is_finite() or not end.is_finite()
                or not Decimal(0) <= start < end <= duration
                or start_f is None or end_f is None
                or (start != 0 and start_f == 0.0) or (end != 0 and end_f == 0.0)
                or not 0.0 <= start_f < end_f <= duration_f
                or any(not _valid_text(row[field], limit) for field, limit in rules)
            ):
                return None
            count += 1
        if not count:
            return None
        counts.append(count)
    return GenerationSuccess(task_id, counts[0], counts[1], duration_f)


def _finish_success(connection: Connection, task_id: UUID, video_id: UUID, now: datetime) -> None:
    connection.execute(_TASKS.update().where(_TASKS.c.task_id == task_id).values(
        progress="succeeded", finished_at=now,
    ))
    connection.execute(_VIDEOS.update().where(_VIDEOS.c.video_id == video_id).values(video_status="pending_review"))


def _finish_failure(connection: Connection, task_id: UUID, reason: str, now: datetime) -> None:
    connection.execute(_TASKS.update().where(_TASKS.c.task_id == task_id).values(
        progress="failed", finished_at=now, failure_reason=reason,
    ))


def record_outcome(engine: Engine, request: GenerationRequest, outcome: GenerationSuccess | GenerationFailure) -> bool:
    with engine.begin() as connection:
        if _lock_current(connection, request.video_id, request.task_id) is None:
            return False
        if isinstance(outcome, GenerationSuccess):
            if outcome.result_batch_id != request.task_id:
                return False
            actual = _verify_batch(connection, request.video_id, request.task_id)
            if (
                actual is None
                or outcome.subtitle_segment_count != actual.subtitle_segment_count
                or outcome.chapter_count != actual.chapter_count
                or float(outcome.duration_seconds) != actual.duration_seconds
            ):
                return False
            _finish_success(connection, request.task_id, request.video_id, datetime.now(UTC))
        else:
            reason = outcome.failure_reason.strip()
            if not reason or not reason.isprintable():
                reason = "视频生成失败，请使用原视频重试。"
            _finish_failure(connection, request.task_id, reason, datetime.now(UTC))
    return True


def _check_send(
    engine: Engine, request: GenerationRequest,
    service: processing_authorization.Service, category: processing_authorization.DataCategory,
) -> None:
    if service not in request.services or _SEND_CATEGORIES.get(service) != category:
        raise processing_authorization.ProcessingAuthorizationError(409, "AUTHORIZATION_SCOPE_INSUFFICIENT")
    with engine.connect() as connection:
        current = connection.execute(generation_tasks.latest_attempt(request.video_id)).mappings().one_or_none()
    if (
        current is None or current["task_id"] != request.task_id or current["progress"] != "processing"
        or current["authorization_id"] != request.authorization_id
    ):
        raise generation_tasks.GenerationError(409, "TASK_NOT_RETRYABLE")
    processing_authorization.require_provider_authorization(engine, request.video_id, request.authorization_id, service)


def dispatch(
    engine: Engine, request: GenerationRequest, processor: GenerationProcessor,
    notifier: AuraBotNotifier | None = None,
) -> None:
    def check_send(
        provided: GenerationRequest, service: processing_authorization.Service,
        data_category: processing_authorization.DataCategory,
    ) -> None:
        if provided != request:
            raise processing_authorization.ProcessingAuthorizationError(409, "AUTHORIZATION_SCOPE_INSUFFICIENT")
        _check_send(engine, request, service, data_category)

    try:
        try:
            outcome = processor(request, engine=engine, check_send=check_send)
        except processing_authorization.ProcessingAuthorizationError as exc:
            outcome = GenerationFailure(_AUTHORIZATION_FAILURES.get(exc.code, "外发授权不可用，请确认后重试。"))
        except generation_tasks.GenerationError:
            return  # 超时或重试已接管此任务。
        if isinstance(outcome, (GenerationSuccess, GenerationFailure)):
            if record_outcome(engine, request, outcome) and notifier is not None:
                notifier.notify(
                    engine, request.course_id, request.task_id,
                    "succeeded" if isinstance(outcome, GenerationSuccess) else "failed",
                )
        elif outcome not in ("ignored", "reconcile"):
            _LOG.warning("Unknown generation outcome for task %s", request.task_id)
    except Exception:
        # 处理器异常时可能已提交完整批次，留给恢复核对，避免重发或覆盖成功结果。
        _LOG.warning("Generation processing or callback was interrupted for task %s", request.task_id)


def recover_processing_tasks(
    engine: Engine, timeout: timedelta = _GENERATION_TIMEOUT, *,
    on_recovered: Callable[[UUID, UUID, GenerationResult], None] | None = None,
) -> int:
    with engine.connect() as connection:
        pending = connection.execute(
            sa.select(_TASKS.c.task_id, _TASKS.c.video_id, _VIDEOS.c.course_id)
            .join(_VIDEOS, _VIDEOS.c.video_id == _TASKS.c.video_id)
            .where(_TASKS.c.progress == "processing")
        ).all()
    changed = 0
    for task_id, video_id, course_id in pending:
        with engine.begin() as connection:
            task = _lock_current(connection, video_id, task_id)
            if task is None:
                continue
            now = datetime.now(UTC)
            started_at = task["started_at"]
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=UTC)
            if _verify_batch(connection, video_id, task_id) is not None:
                _finish_success(connection, task_id, video_id, now)
                result: GenerationResult = "succeeded"
            elif now - started_at >= timeout:
                _finish_failure(connection, task_id, "生成超时：未收到完整结果，请使用原视频重试。", now)
                result = "failed"
            else:
                continue
        changed += 1
        if on_recovered is not None:
            on_recovered(course_id, task_id, result)
    return changed


def _recover_once(timeout: timedelta, notifier: AuraBotNotifier | None) -> list[Callable[[], None]]:
    notifications: list[Callable[[], None]] = []
    try:
        engine = get_engine()
        if notifier is None:
            recover_processing_tasks(engine, timeout)
        else:
            def collect(course_id: UUID, task_id: UUID, result: GenerationResult) -> None:
                notifications.append(partial(notifier.notify, engine, course_id, task_id, result))

            recover_processing_tasks(engine, timeout, on_recovered=collect)
    except (EngineUnavailable, SQLAlchemyError):
        _LOG.warning("Generation recovery could not read the database")
    return notifications


@asynccontextmanager
async def recovery_lifespan(app: FastAPI) -> AsyncIterator[None]:
    # 开机先核对既有任务，后续周期不重叠执行；恢复只读批次，从不重新派发。
    settings = load_settings()
    timeout_seconds = _configured_seconds(settings, "GENERATION_TASK_TIMEOUT_SECONDS", _GENERATION_TIMEOUT_SECONDS)
    timeout = timedelta(seconds=timeout_seconds)
    interval = _configured_seconds(settings, "GENERATION_RECOVERY_INTERVAL_SECONDS", _RECOVERY_INTERVAL)
    notifier = app.state.generation_notifier
    shutdown = asyncio.Event()
    queue: asyncio.Queue[Callable[[], None] | None] = asyncio.Queue(maxsize=_RECOVERY_NOTIFICATION_QUEUE_SIZE)

    async def recover() -> None:
        notifications = await asyncio.to_thread(_recover_once, timeout, notifier)
        dropped = 0
        for notify in notifications:
            try:
                queue.put_nowait(notify)
            except asyncio.QueueFull:
                dropped += 1
        if dropped:
            _LOG.warning("生成恢复通知队列已满，跳过 %d 条通知", dropped)

    async def deliver() -> None:
        while not shutdown.is_set():
            notify = await queue.get()
            if notify is None or shutdown.is_set():
                return
            try:
                await asyncio.to_thread(notify)
            except Exception as error:
                _LOG.warning("生成恢复通知发送中断，类别 %s", type(error).__name__)

    async def run() -> None:
        while not shutdown.is_set():
            try:
                await asyncio.wait_for(shutdown.wait(), timeout=interval)
            except TimeoutError:
                await recover()

    # 先恢复所有状态，再启动独立通知协程。AuraBot 等待与启动、后续扫描解耦。
    await recover()
    delivery = asyncio.create_task(deliver()) if notifier is not None else None
    runner = asyncio.create_task(run())
    try:
        yield
    finally:
        shutdown.set()
        try:
            await runner
        finally:
            if delivery is not None:
                if queue.empty():
                    queue.put_nowait(None)
                await delivery


def _configured_seconds(settings: dict[str, str | None], name: str, default: int) -> int:
    value = settings.get(name)
    if value is None:
        return default
    try:
        seconds = int(value)
        if 0 < seconds <= timedelta.max // timedelta(seconds=1):
            return seconds
    except ValueError:
        pass
    # 恢复扫描也在未启用外部服务时运行，计时参数写错不能阻断整个应用启动。
    _LOG.warning("%s 配置无效，使用默认值 %d 秒。", name, default)
    return default
