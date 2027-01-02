"""学生课内字幕检索与命中上下文查询（#28、#30、#33）。"""

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
import math
from uuid import UUID

from pydantic import BaseModel, Field
import sqlalchemy as sa
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app import models
from app.database import use_connection

DEFAULT_PAGE_SIZE = 20

_VIDEOS = models.videos
_SEGMENTS = models.subtitle_segments
_SEARCH_FROM = _SEGMENTS.join(_VIDEOS, _VIDEOS.c.video_id == _SEGMENTS.c.video_id)
_MAX_SQL_INTEGER = 2**63 - 1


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
    # 使用 SQL 字面量确保 PostgreSQL 通用计划也可匹配部分索引 WHERE confirmation = 'confirmed'。
    return sa.and_(
        _VIDEOS.c.course_id == course_id,
        _VIDEOS.c.video_status == sa.literal_column("'published'"),
        _SEGMENTS.c.confirmation == sa.literal_column("'confirmed'"),
    )


@contextmanager
def _disable_server_prepare(connection: sa.Connection) -> Iterator[None]:
    """在 PostgreSQL 上仅对本次 ILIKE 检索禁用服务端预编译，避免通用计划锁死全表扫。"""
    if connection.dialect.name != "postgresql":
        yield
        return
    raw_connection = getattr(connection, "connection", None)
    driver_connection = getattr(raw_connection, "driver_connection", None)
    if driver_connection is None or not hasattr(driver_connection, "prepare_threshold"):
        yield
        return
    previous = driver_connection.prepare_threshold
    driver_connection.prepare_threshold = None
    try:
        yield
    finally:
        driver_connection.prepare_threshold = previous


def search_subtitles(
    engine: Engine,
    course_id: UUID,
    keyword: str,
    *,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    connection: sa.Connection | None = None,
) -> SubtitleSearchPage:
    """按当前课程可见内容检索字幕，返回去重命中片段数及分页结果。"""
    keyword = _normalize_keyword(keyword)
    _validate_pagination(page, page_size)
    pattern = f"%{_escape_like(keyword)}%"
    condition = sa.and_(_visible_segments(course_id), _SEGMENTS.c.text.ilike(pattern, escape="\\"))
    offset = min((page - 1) * page_size, _MAX_SQL_INTEGER)
    limit = min(page_size, _MAX_SQL_INTEGER)
    if page == 1:
        # 首页使用单层窗口函数一次算出总数与分页结果，避免 CTE 物化开销并共享同一 MVCC 快照。
        statement = (
            sa.select(
                sa.func.count().over().label("total"),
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
            .limit(limit)
        )
    else:
        hits = (
            sa.select(
                _VIDEOS.c.video_id,
                _VIDEOS.c.title.label("video_title"),
                _SEGMENTS.c.segment_id,
                _SEGMENTS.c.text,
                _SEGMENTS.c.start_seconds,
                _SEGMENTS.c.sequence_no,
            )
            .select_from(_SEARCH_FROM)
            .where(condition)
            .cte("search_hits")
        )
        totals = sa.select(sa.func.count().label("total")).select_from(hits).cte("search_total")
        page_rows = (
            sa.select(
                hits.c.video_id,
                hits.c.video_title,
                hits.c.segment_id,
                hits.c.text,
                hits.c.start_seconds,
            )
            .order_by(
                hits.c.video_id.asc(),
                hits.c.start_seconds.asc(),
                hits.c.sequence_no.asc(),
            )
            .offset(offset)
            .limit(limit)
            .cte("search_page")
        )
        statement = (
            sa.select(
                totals.c.total,
                page_rows.c.video_id,
                page_rows.c.video_title,
                page_rows.c.segment_id,
                page_rows.c.text,
                page_rows.c.start_seconds,
            )
            .select_from(totals.outerjoin(page_rows, sa.true()))
        )
    try:
        with use_connection(engine, connection) as conn:
            with _disable_server_prepare(conn):
                rows = conn.execute(statement).mappings().all()
        total = int(rows[0]["total"]) if rows else 0
        items = [
            SearchHit(
                video_id=row["video_id"],
                video_title=row["video_title"],
                segment_id=row["segment_id"],
                text=row["text"],
                start_seconds=_seconds(row["start_seconds"]),
            )
            for row in rows
            if row["segment_id"] is not None
        ]
    except (SQLAlchemyError, ValueError, OverflowError):
        raise SearchError(503, "COURSE_UNAVAILABLE") from None
    return SubtitleSearchPage(items=items, page=page, page_size=page_size, total=total)


def get_subtitle_context(
    engine: Engine,
    course_id: UUID,
    video_id: UUID,
    segment_id: UUID,
    *,
    connection: sa.Connection | None = None,
) -> SubtitleContext:
    """返回命中字幕及同视频可见字幕中紧邻的前后各一条。"""
    try:
        with use_connection(engine, connection) as conn:
            rows = conn.execute(
                sa.select(
                    _VIDEOS.c.video_id,
                    _SEGMENTS.c.segment_id,
                    _SEGMENTS.c.text,
                    _SEGMENTS.c.start_seconds,
                    _SEGMENTS.c.end_seconds,
                )
                .select_from(
                    _VIDEOS.outerjoin(
                        _SEGMENTS,
                        sa.and_(
                            _SEGMENTS.c.video_id == _VIDEOS.c.video_id,
                            _SEGMENTS.c.confirmation == "confirmed",
                        ),
                    )
                )
                .where(
                    _VIDEOS.c.course_id == course_id,
                    _VIDEOS.c.video_id == video_id,
                    _VIDEOS.c.video_status == "published",
                )
                .order_by(_SEGMENTS.c.start_seconds.asc(), _SEGMENTS.c.sequence_no.asc())
            ).mappings().all()
        if not rows:
            raise SearchError(404, "VIDEO_NOT_FOUND")
        if rows[0]["segment_id"] is None:
            raise SearchError(404, "TARGET_NOT_FOUND")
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
