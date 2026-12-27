"""首次生成、原视频重试和任务状态的持久化。"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, field_validator
import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine, RowMapping
from sqlalchemy.exc import IntegrityError

from app import models, processing_authorization, video_playback

_TASKS = models.generation_tasks
_VIDEOS = models.videos
_ATTEMPT_UNIQUES = {"uq_generation_tasks_processing_video", "uq_generation_tasks_video_attempt"}


class GenerationError(Exception):
    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code


@dataclass(frozen=True)
class GenerationRequest:
    """事务提交后的内部派发参数。"""

    task_id: UUID
    video_id: UUID
    course_id: UUID
    storage_key: str = field(repr=False)
    attempt_no: int
    authorization_id: UUID
    services: tuple[processing_authorization.Service, ...] = ("asr", "llm")


class GenerationAttempt(BaseModel):
    task_id: UUID
    attempt_no: int
    progress: Literal["processing", "succeeded", "failed"]
    failure_reason: str | None
    started_at: AwareDatetime
    finished_at: AwareDatetime | None

    @field_validator("started_at", "finished_at", mode="before")
    @classmethod
    def ensure_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value


class GenerationStatus(BaseModel):
    generation: GenerationAttempt | None
    video_status: Literal["draft", "pending_review", "published"]


def latest_attempt(video_id: UUID) -> sa.Select:
    return sa.select(_TASKS).where(_TASKS.c.video_id == video_id).order_by(_TASKS.c.attempt_no.desc()).limit(1)


def read_status(engine: Engine, course_id: UUID, video_id: UUID) -> GenerationStatus:
    # 一条查询取得任务和视频状态，两者来自同一个数据库快照。
    latest_id = latest_attempt(video_id).with_only_columns(_TASKS.c.task_id).correlate(None).scalar_subquery()
    statement = sa.select(_VIDEOS.c.video_status, *_TASKS.c).select_from(
        _VIDEOS.outerjoin(_TASKS, _TASKS.c.task_id == latest_id)
    ).where(_VIDEOS.c.course_id == course_id, _VIDEOS.c.video_id == video_id)
    with engine.connect() as connection:
        row = connection.execute(statement).mappings().one_or_none()
    if row is None:
        raise GenerationError(404, "VIDEO_NOT_FOUND")
    return GenerationStatus(
        generation=GenerationAttempt.model_validate(row) if row["task_id"] is not None else None,
        video_status=row["video_status"],
    )


def locked_video(connection: Connection, video_id: UUID, course_id: UUID | None = None) -> RowMapping | None:
    statement = sa.select(_VIDEOS).where(_VIDEOS.c.video_id == video_id)
    if course_id is not None:
        statement = statement.where(_VIDEOS.c.course_id == course_id)
    return connection.execute(statement.with_for_update()).mappings().one_or_none()


def _check_source(storage_key: str) -> None:
    try:
        with video_playback.open_media(storage_key):
            pass
    except video_playback.VideoMediaMissing:
        raise GenerationError(409, "TASK_NOT_RETRYABLE") from None
    except video_playback.VideoMediaUnavailable:
        raise GenerationError(503, "VIDEO_SERVICE_UNAVAILABLE") from None


def _observed_retry(connection: Connection, course_id: UUID, video_id: UUID) -> RowMapping | None:
    # 锁等待期间本次尝试可能已经结束，不能将旧请求用到另一条失败记录。
    statement = latest_attempt(video_id).join(
        _VIDEOS, _VIDEOS.c.video_id == _TASKS.c.video_id,
    ).where(_VIDEOS.c.course_id == course_id).with_only_columns(_TASKS.c.task_id, _TASKS.c.progress)
    return connection.execute(statement).mappings().one_or_none()


def _next_attempt(
    current: RowMapping | None, observed: RowMapping | None, *, retry: bool,
) -> int:
    if (
        (current is not None and current["progress"] == "processing")
        or (observed is not None and observed["progress"] == "processing")
    ):
        raise GenerationError(409, "TASK_IN_PROGRESS")
    if not retry and current is None:
        return 1
    if (
        retry and current is not None and observed is not None
        and current["task_id"] == observed["task_id"] and current["progress"] == observed["progress"] == "failed"
    ):
        return current["attempt_no"] + 1
    raise GenerationError(409, "TASK_NOT_RETRYABLE")


def admit_generation(
    engine: Engine, course_id: UUID, video_id: UUID, *, retry: bool, processor_ready: bool,
    require_recipients: Callable[[Connection, UUID, UUID], None] | None = None,
) -> GenerationRequest:
    """仅在同一事务确认视频、当前尝试和授权后才写任务。"""
    try:
        with engine.begin() as connection:
            observed = _observed_retry(connection, course_id, video_id) if retry else None
            video = locked_video(connection, video_id, course_id)
            if video is None:
                raise GenerationError(404, "VIDEO_NOT_FOUND")
            current = connection.execute(latest_attempt(video_id)).mappings().one_or_none()
            attempt_no = _next_attempt(current, observed, retry=retry)
            if video["video_status"] != "draft" or not video["storage_key"]:
                raise GenerationError(409, "TASK_NOT_RETRYABLE")
            authorization_id = processing_authorization.require_generation_authorization(connection, course_id, video_id)
            if require_recipients is not None:
                require_recipients(connection, video_id, authorization_id)
            _check_source(video["storage_key"])
            if not processor_ready:
                raise GenerationError(503, "VIDEO_SERVICE_UNAVAILABLE")
            task_id = uuid4()
            connection.execute(_TASKS.insert().values(
                task_id=task_id, video_id=video_id, attempt_no=attempt_no, progress="processing",
                authorization_id=authorization_id, started_at=datetime.now(UTC),
            ))
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) in _ATTEMPT_UNIQUES:
            raise GenerationError(409, "TASK_IN_PROGRESS") from None
        raise
    return GenerationRequest(task_id, video_id, course_id, video["storage_key"], attempt_no, authorization_id)
