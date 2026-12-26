"""字幕校对。复用生成、审核构件注册的表和统一的视频行锁顺序。"""

from datetime import UTC, datetime
from decimal import Decimal
import logging
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, ValidationError, field_validator, model_validator
import sqlalchemy as sa
from sqlalchemy.engine import RowMapping

from app import auth, content_review, models, permissions
from app.courses import PermissionDenied

logger = logging.getLogger(__name__)


class SubtitleEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_version: Annotated[int, Field(ge=1)]
    text: str | None = None
    start_seconds: FiniteFloat | None = None
    end_seconds: FiniteFloat | None = None
    acknowledge_access_suspension: bool = False

    @field_validator("text")
    @classmethod
    def clean_text(cls, value: str | None) -> str:
        if value is None or not value.strip() or "\x00" in value:
            raise ValueError("字幕文本无效")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("字幕文本无效") from None
        return value.strip()

    @model_validator(mode="after")
    def validate_changes(self):
        if {"start_seconds", "end_seconds"} & self.model_fields_set:
            if self.start_seconds is None or self.end_seconds is None:
                raise ValueError("须同时提供起止时间")
        elif self.text is None:
            raise ValueError("请提供修改内容")
        return self


class Segment(BaseModel):
    segment_id: UUID
    sequence_no: int
    text: str
    start_seconds: float
    end_seconds: float
    confirmation: Literal["pending", "confirmed"]
    version: int
    updated_at: datetime

    @field_validator("updated_at")
    @classmethod
    def normalize_time(cls, value: datetime) -> datetime:
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


class Unconfirmed(BaseModel):
    subtitle_segment: int
    chapter: int


class SubtitleSaved(BaseModel):
    segment: Segment
    video_status: Literal["pending_review"] = "pending_review"
    content_version: int
    access_suspended: bool
    unconfirmed: Unconfirmed


class EditError(Exception):
    def __init__(self, status: int, code: str, **details):
        super().__init__(code)
        self.status_code = status
        self.detail = {"code": code, **details}


def require_reviewer(
    engine: sa.Engine, actor: auth.UserIdentity, course_id: UUID, video_id: UUID, segment_id: UUID,
) -> None:
    try:
        permissions.require_course_permission(engine, actor, course_id, permissions.CourseAction.CONTENT_REVIEW)
    except PermissionDenied:
        logger.warning(
            "subtitle_edit_forbidden user_id=%s course_id=%s video_id=%s segment_id=%s",
            actor.id, course_id, video_id, segment_id,
        )
        raise


def _pending(connection: sa.Connection, table: sa.Table, video_id: UUID) -> int:
    return int(
        connection.scalar(sa.select(sa.func.count()).select_from(table).where(
            table.c.video_id == video_id, table.c.confirmation == "pending",
        ))
        or 0
    )


def _serialize_segment(row: RowMapping, duration: Decimal) -> Segment:
    bounds = content_review._validated_range_floats(row["start_seconds"], row["end_seconds"], duration)
    if bounds is None or not content_review._valid_stored_text(row["text"]):
        raise EditError(409, "CONTENT_NOT_READY")
    start_f, end_f = bounds
    try:
        segment = Segment(
            segment_id=row["segment_id"],
            sequence_no=row["sequence_no"],
            text=row["text"],
            start_seconds=start_f,
            end_seconds=end_f,
            confirmation=row["confirmation"],
            version=row["version"],
            updated_at=row["updated_at"],
        )
    except ValidationError:
        raise EditError(409, "CONTENT_NOT_READY") from None
    if segment.sequence_no < 1 or segment.version < 1:
        raise EditError(409, "CONTENT_NOT_READY")
    return segment


def _serialize_segment_conflict(row: RowMapping) -> dict[str, Any]:
    """序列化冲突时的当前字幕；允许旧时间超视频时长或空白文本，但拒绝非 UTF-8/NUL 或非有限浮点。"""
    text = row["text"]
    if not isinstance(text, str) or "\x00" in text or not content_review._is_valid_utf8(text):
        raise EditError(409, "CONTENT_NOT_READY")
    bounds = content_review._conflict_range_floats(row["start_seconds"], row["end_seconds"])
    if bounds is None:
        raise EditError(409, "CONTENT_NOT_READY")
    start_f, end_f = bounds
    try:
        segment = Segment(
            segment_id=row["segment_id"],
            sequence_no=row["sequence_no"],
            text=text,
            start_seconds=start_f,
            end_seconds=end_f,
            confirmation=row["confirmation"],
            version=row["version"],
            updated_at=row["updated_at"],
        )
    except ValidationError:
        raise EditError(409, "CONTENT_NOT_READY") from None
    if segment.sequence_no < 1 or segment.version < 1:
        raise EditError(409, "CONTENT_NOT_READY")
    return segment.model_dump(mode="json")


def save_subtitle(
    engine: sa.Engine, course_id: UUID, video_id: UUID, segment_id: UUID, operator_id: UUID, edit: SubtitleEdit,
) -> SubtitleSaved:
    """路由验权后调用。C、D 负责迁移，缺少依赖时不写入任何内容。"""
    tables = models.metadata.tables
    videos = tables.get("videos")
    tasks = tables.get("generation_tasks")
    segments = tables.get("subtitle_segments")
    chapters = tables.get("chapters")
    revision_logs = tables.get("revision_logs")
    if (
        videos is None
        or tasks is None
        or segments is None
        or chapters is None
        or revision_logs is None
        or not {"duration_seconds", "content_version"} <= set(videos.c.keys())
        or not {"task_id", "video_id", "attempt_no", "progress"} <= set(tasks.c.keys())
        or "generation_task_id" not in segments.c
        or "generation_task_id" not in chapters.c
    ):
        raise EditError(503, "VIDEO_SERVICE_UNAVAILABLE")

    with engine.begin() as connection:
        video = connection.execute(sa.select(
            videos.c.video_status, videos.c.duration_seconds, videos.c.content_version,
        ).where(videos.c.course_id == course_id, videos.c.video_id == video_id).with_for_update()).one_or_none()
        if not video:
            raise EditError(404, "VIDEO_NOT_FOUND")
        duration = content_review._valid_duration(video.duration_seconds)
        if video.video_status not in ("pending_review", "published") or duration is None:
            raise EditError(409, "CONTENT_NOT_READY")
        if content_review.check_consistent_batch(
            connection, video_id, tasks=tasks, segments=segments, chapters=chapters,
        ) is None:
            raise EditError(409, "CONTENT_NOT_READY")

        target = sa.and_(segments.c.video_id == video_id, segments.c.segment_id == segment_id)
        row = connection.execute(sa.select(segments).where(target).with_for_update()).mappings().one_or_none()
        if row is None:
            raise EditError(404, "SEGMENT_NOT_FOUND")

        start_dec: Decimal | None = None
        end_dec: Decimal | None = None
        new_bounds: tuple[float, float] | None = None
        if edit.start_seconds is not None and edit.end_seconds is not None:
            start_dec = content_review._as_decimal(edit.start_seconds)
            end_dec = content_review._as_decimal(edit.end_seconds)
            new_bounds = content_review._validated_range_floats(start_dec, end_dec, duration)
            if start_dec is None or end_dec is None or new_bounds is None:
                raise EditError(422, "INVALID_REQUEST", video_duration_seconds=float(duration))

        suspended = video.video_status == "published"
        if suspended and not edit.acknowledge_access_suspension:
            raise EditError(409, "ACCESS_SUSPENSION_NOT_ACKNOWLEDGED")
        if row["version"] != edit.expected_version:
            raise EditError(409, "CONTENT_CONFLICT", current=_serialize_segment_conflict(row))

        # 校验更新后的最终文本与时间范围，允许用合法新值修复损坏旧值，拒绝未修复的写请求带出非法数据
        effective_text = edit.text if edit.text is not None else row["text"]
        effective_start = start_dec if start_dec is not None else row["start_seconds"]
        effective_end = end_dec if end_dec is not None else row["end_seconds"]
        if (
            not content_review._valid_stored_text(effective_text)
            or not content_review._valid_stored_range(effective_start, effective_end, duration)
        ):
            raise EditError(409, "CONTENT_NOT_READY")

        db_updates: dict[str, Any] = {}
        old_delta: dict[str, Any] = {}
        new_delta: dict[str, Any] = {}
        if edit.text is not None and edit.text != row["text"]:
            db_updates["text"] = edit.text
            old_delta["text"] = row["text"]
            new_delta["text"] = edit.text
        if start_dec is not None and end_dec is not None and new_bounds is not None:
            time_updates, time_old, time_new = content_review.compute_time_range_delta(
                row, start_dec, end_dec, new_bounds, duration,
            )
            db_updates.update(time_updates)
            old_delta.update(time_old)
            new_delta.update(time_new)
        if not db_updates:
            raise EditError(422, "INVALID_REQUEST")

        now = datetime.now(UTC)
        updated = connection.execute(
            segments.update().where(target, segments.c.version == edit.expected_version)
            .values(**db_updates, confirmation="pending", version=segments.c.version + 1, updated_at=now)
            .returning(*segments.c)
        ).mappings().one_or_none()
        if updated is None:
            latest = connection.execute(sa.select(segments).where(target)).mappings().one_or_none()
            if latest is None:
                raise EditError(404, "SEGMENT_NOT_FOUND")
            raise EditError(409, "CONTENT_CONFLICT", current=_serialize_segment_conflict(latest))

        after = _serialize_segment(updated, duration)
        version = connection.execute(
            videos.update().where(videos.c.video_id == video_id)
            .values(video_status="pending_review", content_version=videos.c.content_version + 1)
            .returning(videos.c.content_version)
        ).scalar_one()

        old_delta["version"] = row["version"]
        new_delta["version"] = after.version
        if row["confirmation"] != "pending":
            old_delta["confirmation"] = row["confirmation"]
            new_delta["confirmation"] = "pending"
        connection.execute(revision_logs.insert().values(
            revision_id=uuid4(), action="edit", segment_id=segment_id, operator_id=operator_id, operated_at=now,
            old_value=old_delta,
            new_value=new_delta,
        ))
        return SubtitleSaved(
            segment=after, content_version=version, access_suspended=suspended,
            unconfirmed=Unconfirmed(
                subtitle_segment=_pending(connection, segments, video_id),
                chapter=_pending(connection, chapters, video_id),
            ),
        )
