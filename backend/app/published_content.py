"""学生播放页的已发布字幕、章节目录与章节定位（#32）。"""

from decimal import Decimal
from typing import Annotated, Literal, TypeVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError
import sqlalchemy as sa
from sqlalchemy.engine import Engine

from app import content_review, models, videos


class PublishedContentError(Exception):
    """仅向学生返回可公开的错误码。"""

    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code


class _PublishedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence_no: Annotated[int, Field(ge=1)]
    start_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    end_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    ai_generated: bool
    confirmation: Literal["confirmed"]


class PublishedSubtitleSegment(_PublishedItem):
    segment_id: UUID
    text: Annotated[str, Field(min_length=1)]


class PublishedChapter(_PublishedItem):
    chapter_id: UUID
    title: Annotated[str, Field(min_length=1, max_length=content_review.CHAPTER_TITLE_MAX_LENGTH)]
    summary: Annotated[str, Field(min_length=1, max_length=content_review.CHAPTER_SUMMARY_MAX_LENGTH)]


class PublishedSubtitleList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    video_id: UUID
    items: list[PublishedSubtitleSegment]


class PublishedChapterList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    video_id: UUID
    items: list[PublishedChapter]


class PublishedChapterPosition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_id: UUID
    start_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]


_Item = TypeVar("_Item", bound=_PublishedItem)


def _read_confirmed(
    engine: Engine, course_id: UUID, video_id: UUID,
    table: sa.Table, item_type: type[_Item], *fields: sa.Column,
) -> list[_Item]:
    video = models.videos.c
    content = table.c
    task = models.generation_tasks.c
    # 视频可见性与内容读取共用一个查询。确认条件放在 JOIN 上，保留没有可见条目的已发布视频。
    statement = (
        sa.select(
            video.duration_seconds, *fields, content.sequence_no, content.start_seconds,
            content.end_seconds, content.confirmation, task.task_id.is_not(None).label("ai_generated"),
        )
        .select_from(models.videos)
        .outerjoin(table, sa.and_(content.video_id == video.video_id, content.confirmation == "confirmed"))
        .outerjoin(models.generation_tasks, sa.and_(
            task.task_id == content.generation_task_id, task.video_id == content.video_id,
        ))
        .where(videos._published_in_course(course_id), video.video_id == video_id)
        .order_by(content.start_seconds, content.sequence_no)
    )
    with engine.connect() as connection:
        rows = connection.execute(statement).mappings().all()
    if not rows:
        raise PublishedContentError(404, "VIDEO_NOT_FOUND")
    if rows[0]["sequence_no"] is None:
        return []

    items = []
    for row in rows:
        item = dict(row)
        duration = item.pop("duration_seconds")
        start, end = item["start_seconds"], item["end_seconds"]
        # 历史视频可能没有时长，仍可显示有效区间。点击定位时另行检查时长。
        if duration is None:
            bounds = content_review._conflict_range_floats(start, end)
        else:
            bounds = content_review._validated_range_floats(start, end, duration)
        if bounds is None:
            raise PublishedContentError(503, "VIDEO_SERVICE_UNAVAILABLE")
        item["start_seconds"], item["end_seconds"] = bounds
        try:
            items.append(item_type.model_validate(item))
        except ValidationError:
            raise PublishedContentError(503, "VIDEO_SERVICE_UNAVAILABLE") from None
    return items


def list_subtitle_segments(engine: Engine, course_id: UUID, video_id: UUID) -> PublishedSubtitleList:
    segments = models.subtitle_segments
    items = _read_confirmed(
        engine, course_id, video_id, segments, PublishedSubtitleSegment, segments.c.segment_id, segments.c.text,
    )
    return PublishedSubtitleList(video_id=video_id, items=items)


def list_chapters(engine: Engine, course_id: UUID, video_id: UUID) -> PublishedChapterList:
    chapters = models.chapters
    items = _read_confirmed(
        engine, course_id, video_id, chapters, PublishedChapter,
        chapters.c.chapter_id, chapters.c.title, chapters.c.summary,
    )
    return PublishedChapterList(video_id=video_id, items=items)


def _position_seconds(start: object, duration: object) -> float:
    # 起点与时长在数据库原值和 JSON 数值下都须满足 0 ≤ 起点 < 时长。
    if not isinstance(start, Decimal) or not isinstance(duration, Decimal):
        raise PublishedContentError(409, "INVALID_POSITION")
    bounds = content_review._conflict_range_floats(start, duration)
    if bounds is None:
        raise PublishedContentError(409, "INVALID_POSITION")
    return bounds[0]


def get_chapter_position(
    engine: Engine, course_id: UUID, video_id: UUID, chapter_id: UUID,
) -> PublishedChapterPosition:
    """点击目录时按稳定 ID 查询当前已发布版本的起点，不使用客户端缓存的时间。"""
    video = models.videos.c
    chapter = models.chapters.c
    # 只查指定章节，使用同一条语句区分视频不可见和章节不可见。
    statement = (
        sa.select(video.duration_seconds, chapter.chapter_id, chapter.start_seconds)
        .select_from(models.videos)
        .outerjoin(models.chapters, sa.and_(
            chapter.video_id == video.video_id,
            chapter.chapter_id == chapter_id,
            chapter.confirmation == "confirmed",
        ))
        .where(videos._published_in_course(course_id), video.video_id == video_id)
    )
    with engine.connect() as connection:
        row = connection.execute(statement).one_or_none()
    if row is None:
        raise PublishedContentError(404, "VIDEO_NOT_FOUND")
    if row.chapter_id is None:
        raise PublishedContentError(404, "TARGET_NOT_FOUND")
    return PublishedChapterPosition(
        chapter_id=row.chapter_id,
        start_seconds=_position_seconds(row.start_seconds, row.duration_seconds),
    )
