"""字幕校对。复用生成、审核构件注册的表和统一的视频行锁顺序。"""

from datetime import UTC, datetime
import logging
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, field_validator, model_validator
import sqlalchemy as sa

from app import auth, models, permissions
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
    return connection.scalar(sa.select(sa.func.count()).select_from(table).where(
        table.c.video_id == video_id, table.c.confirmation == "pending",
    ))


def save_subtitle(
    engine: sa.Engine, course_id: UUID, video_id: UUID, segment_id: UUID, operator_id: UUID, edit: SubtitleEdit,
) -> SubtitleSaved:
    """路由验权后调用。C、D 负责迁移，缺少依赖时不写入任何内容。"""
    tables = models.metadata.tables
    videos = tables["videos"]
    if not (
        {"subtitle_segments", "chapters", "revision_logs"} <= tables.keys()
        and {"duration_seconds", "content_version"} <= set(videos.c.keys())
    ):
        raise EditError(503, "VIDEO_SERVICE_UNAVAILABLE")
    segments = tables["subtitle_segments"]
    with engine.begin() as connection:
        video = connection.execute(sa.select(
            videos.c.video_status, videos.c.duration_seconds, videos.c.content_version,
        ).where(videos.c.course_id == course_id, videos.c.video_id == video_id).with_for_update()).one_or_none()
        if not video:
            raise EditError(404, "VIDEO_NOT_FOUND")
        if video.video_status not in ("pending_review", "published") or video.duration_seconds is None:
            raise EditError(409, "CONTENT_NOT_READY")

        target = sa.and_(segments.c.video_id == video_id, segments.c.segment_id == segment_id)
        row = connection.execute(sa.select(segments).where(target).with_for_update()).mappings().one_or_none()
        if row is None:
            raise EditError(404, "SEGMENT_NOT_FOUND")
        before = Segment.model_validate(row)
        if edit.start_seconds is not None and edit.end_seconds is not None:
            duration = float(video.duration_seconds)
            if not 0 <= edit.start_seconds < edit.end_seconds <= duration:
                raise EditError(422, "INVALID_REQUEST", video_duration_seconds=duration)

        suspended = video.video_status == "published"
        if suspended and not edit.acknowledge_access_suspension:
            raise EditError(409, "ACCESS_SUSPENSION_NOT_ACKNOWLEDGED")
        if before.version != edit.expected_version:
            raise EditError(409, "CONTENT_CONFLICT", current=before.model_dump(mode="json"))

        submitted = edit.model_dump(include={"text", "start_seconds", "end_seconds"}, exclude_none=True)
        changes = {name: value for name, value in submitted.items() if getattr(before, name) != value}
        if not changes:
            raise EditError(422, "INVALID_REQUEST")

        now = datetime.now(UTC)
        updated = connection.execute(
            segments.update().where(target, segments.c.version == edit.expected_version)
            .values(**changes, confirmation="pending", version=segments.c.version + 1, updated_at=now)
            .returning(*segments.c)
        ).mappings().one_or_none()
        if updated is None:
            raise EditError(409, "CONTENT_CONFLICT")
        after = Segment.model_validate(updated)
        version = connection.execute(
            videos.update().where(videos.c.video_id == video_id)
            .values(video_status="pending_review", content_version=videos.c.content_version + 1)
            .returning(videos.c.content_version)
        ).scalar_one()
        log_fields = {*changes, "version"}
        if before.confirmation != after.confirmation:
            log_fields.add("confirmation")
        connection.execute(tables["revision_logs"].insert().values(
            revision_id=uuid4(), action="edit", segment_id=segment_id, operator_id=operator_id, operated_at=now,
            old_value=before.model_dump(mode="json", include=log_fields),
            new_value=after.model_dump(mode="json", include=log_fields),
        ))
        return SubtitleSaved(
            segment=after, content_version=version, access_suspended=suspended,
            unconfirmed=Unconfirmed(
                subtitle_segment=_pending(connection, segments, video_id),
                chapter=_pending(connection, tables["chapters"], video_id),
            ),
        )
