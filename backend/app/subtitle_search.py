"""学生课内字幕检索与命中上下文查询（#28、#30、#33）。"""

from decimal import Decimal
import math
from uuid import UUID

from pydantic import BaseModel, Field
import sqlalchemy as sa
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app import models

DEFAULT_PAGE_SIZE = 20

_VIDEOS = models.videos
_SEGMENTS = models.subtitle_segments
_SEARCH_FROM = _SEGMENTS.join(_VIDEOS, _VIDEOS.c.video_id == _SEGMENTS.c.video_id)


class SearchError(Exception):
    """检索领域的结构化业务异常。"""

    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code


class SearchHit(BaseModel):
    video_id: UUID
    video_title: str
    segment_id: UUID
    text: str
    start_seconds: float


class SubtitleSearchPage(BaseModel):
    items: list[SearchHit]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1)
    total: int = Field(ge=0)


class ContextItem(BaseModel):
    segment_id: UUID
    text: str
    start_seconds: float
    end_seconds: float


class SubtitleContext(BaseModel):
    video_id: UUID
    hit_segment_id: UUID
    items: list[ContextItem] = Field(min_length=1, max_length=3)


def _normalize_keyword(keyword: str) -> str:
    if not isinstance(keyword, str) or "\x00" in keyword:
        raise SearchError(422, "INVALID_REQUEST")
    try:
        keyword.encode("utf-8")
    except UnicodeEncodeError:
        raise SearchError(422, "INVALID_REQUEST") from None
    cleaned = keyword.strip()
    if not cleaned:
        raise SearchError(422, "INVALID_REQUEST")
    return cleaned


def _validate_pagination(page: int, page_size: int) -> None:
    if (
        isinstance(page, bool) or isinstance(page_size, bool)
        or page < 1 or page_size < 1
    ):
        raise SearchError(422, "INVALID_REQUEST")


def _escape_like(keyword: str) -> str:
    """转义 LIKE/ILIKE 通配符，使关键词按字面量匹配。"""
    return keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _seconds(value: object) -> float:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("时间不是有限数值。")
        result = float(value)
    elif isinstance(value, (int, float)):
        result = float(value)
    else:
        result = float(str(value))
    if not math.isfinite(result):
        raise ValueError("时间不是有限数值。")
    return 0.0 if result == 0 else result


def _visible_segments(course_id: UUID) -> sa.ColumnElement[bool]:
    return sa.and_(
        _VIDEOS.c.course_id == course_id,
        _VIDEOS.c.video_status == "published",
        _SEGMENTS.c.confirmation == "confirmed",
    )


def search_subtitles(
    engine: Engine,
    course_id: UUID,
    keyword: str,
    *,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> SubtitleSearchPage:
    """按当前课程可见内容检索字幕，返回去重命中片段数及分页结果。"""
    keyword = _normalize_keyword(keyword)
    _validate_pagination(page, page_size)
    pattern = f"%{_escape_like(keyword)}%"
    condition = sa.and_(_visible_segments(course_id), _SEGMENTS.c.text.ilike(pattern, escape="\\"))
    try:
        with engine.connect() as connection:
            total = int(
                connection.scalar(
                    sa.select(sa.func.count()).select_from(_SEARCH_FROM).where(condition)
                )
                or 0
            )
            offset = (page - 1) * page_size
            rows = []
            if offset < total:
                rows = connection.execute(
                    sa.select(
                        _VIDEOS.c.video_id,
                        _VIDEOS.c.title.label("video_title"),
                        _SEGMENTS.c.segment_id,
                        _SEGMENTS.c.text,
                        _SEGMENTS.c.start_seconds,
                    )
                    .select_from(_SEARCH_FROM)
                    .where(condition)
                    .order_by(
                        _VIDEOS.c.video_id.asc(),
                        _SEGMENTS.c.start_seconds.asc(),
                        _SEGMENTS.c.sequence_no.asc(),
                    )
                    .offset(offset)
                    .limit(min(page_size, total - offset))
                ).mappings().all()
        items = [
            SearchHit(
                video_id=row["video_id"],
                video_title=row["video_title"],
                segment_id=row["segment_id"],
                text=row["text"],
                start_seconds=_seconds(row["start_seconds"]),
            )
            for row in rows
        ]
    except (SQLAlchemyError, ValueError, OverflowError):
        raise SearchError(503, "COURSE_UNAVAILABLE") from None
    return SubtitleSearchPage(items=items, page=page, page_size=page_size, total=total)


def get_subtitle_context(
    engine: Engine,
    course_id: UUID,
    video_id: UUID,
    segment_id: UUID,
) -> SubtitleContext:
    """返回命中字幕及同视频可见字幕中紧邻的前后各一条。"""
    try:
        with engine.connect() as connection:
            visible_video = connection.execute(
                sa.select(_VIDEOS.c.video_id).where(
                    _VIDEOS.c.course_id == course_id,
                    _VIDEOS.c.video_id == video_id,
                    _VIDEOS.c.video_status == "published",
                )
            ).scalar_one_or_none()
            if visible_video is None:
                raise SearchError(404, "VIDEO_NOT_FOUND")

            visible_hit = connection.execute(
                sa.select(_SEGMENTS.c.segment_id).where(
                    _SEGMENTS.c.video_id == video_id,
                    _SEGMENTS.c.segment_id == segment_id,
                    _SEGMENTS.c.confirmation == "confirmed",
                )
            ).scalar_one_or_none()
            if visible_hit is None:
                raise SearchError(404, "TARGET_NOT_FOUND")

            rows = connection.execute(
                sa.select(
                    _SEGMENTS.c.segment_id,
                    _SEGMENTS.c.text,
                    _SEGMENTS.c.start_seconds,
                    _SEGMENTS.c.end_seconds,
                )
                .where(
                    _SEGMENTS.c.video_id == video_id,
                    _SEGMENTS.c.confirmation == "confirmed",
                )
                .order_by(_SEGMENTS.c.start_seconds.asc(), _SEGMENTS.c.sequence_no.asc())
            ).mappings().all()
        hit_index = next(
            (index for index, row in enumerate(rows) if row["segment_id"] == segment_id),
            None,
        )
        if hit_index is None:
            raise SearchError(404, "TARGET_NOT_FOUND")
        selected = rows[max(0, hit_index - 1): hit_index + 2]
        items = [
            ContextItem(
                segment_id=row["segment_id"],
                text=row["text"],
                start_seconds=_seconds(row["start_seconds"]),
                end_seconds=_seconds(row["end_seconds"]),
            )
            for row in selected
        ]
    except SearchError:
        raise
    except (SQLAlchemyError, ValueError, OverflowError):
        raise SearchError(503, "VIDEO_SERVICE_UNAVAILABLE") from None
    return SubtitleContext(video_id=video_id, hit_segment_id=segment_id, items=items)
