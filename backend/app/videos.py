"""课程视频的元数据查询。"""

from datetime import datetime
from decimal import Decimal
import math
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Engine, RowMapping

from app import models

_COLUMNS = models.videos.c
_VIDEO_SUMMARY = sa.select(
    _COLUMNS.video_id, _COLUMNS.course_id, _COLUMNS.title, _COLUMNS.original_filename,
    _COLUMNS.uploaded_at, _COLUMNS.video_status,
)


class PositionError(Exception):
    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code


def list_uploaded_videos(engine: Engine, course_id: UUID) -> list[RowMapping]:
    """返回已通过课程权限校验的目标课程的上传记录。"""
    statement = _VIDEO_SUMMARY.where(_COLUMNS.course_id == course_id).order_by(
        _COLUMNS.uploaded_at.desc(), _COLUMNS.video_id.asc(),
    )
    with engine.connect() as connection:
        return list(connection.execute(statement).mappings())


def _published_in_course(course_id: UUID) -> sa.ColumnElement[bool]:
    return sa.and_(_COLUMNS.course_id == course_id, _COLUMNS.video_status == "published")


def list_published_videos(engine: Engine, course_id: UUID) -> list[RowMapping]:
    """返回本课已发布视频的学生端列表字段。"""
    statement = sa.select(_COLUMNS.video_id, _COLUMNS.title, _COLUMNS.video_status, _COLUMNS.duration_seconds).where(
        _published_in_course(course_id),
    ).order_by(_COLUMNS.uploaded_at.desc(), _COLUMNS.video_id.asc())
    with engine.connect() as connection:
        return list(connection.execute(statement).mappings())


def published_video_storage_key(engine: Engine, course_id: UUID, video_id: UUID) -> str | None:
    """返回目标课程下指定已发布视频的存储键。"""
    statement = sa.select(_COLUMNS.storage_key).where(
        _published_in_course(course_id), _COLUMNS.video_id == video_id,
    )
    with engine.connect() as connection:
        return connection.execute(statement).scalar_one_or_none()


def _position_seconds(start: object, duration: object) -> float:
    """先校验数据库原值，再防止转为播放器数值后下溢到零或舍入到视频末尾。"""
    if (
        not isinstance(start, Decimal) or not isinstance(duration, Decimal)
        or not start.is_finite() or not duration.is_finite()
        or not 0 <= start < duration
    ):
        raise PositionError(409, "INVALID_POSITION")
    seconds, length = float(start), float(duration)
    if not math.isfinite(length) or seconds >= length or (start != 0 and seconds == 0):
        raise PositionError(409, "INVALID_POSITION")
    return seconds


def published_subtitle_position(engine: Engine, course_id: UUID, video_id: UUID, segment_id: UUID) -> float:
    """课程验权后按稳定片段 ID 读取最新起点，不依赖搜索结果中的时间。"""
    segments = models.subtitle_segments.c
    # 将片段可见性条件放在连接上，一次查询即可区分视频不可见和视频内找不到目标。
    statement = (
        sa.select(_COLUMNS.duration_seconds, segments.segment_id, segments.start_seconds)
        .select_from(models.videos)
        .outerjoin(models.subtitle_segments, sa.and_(
            segments.video_id == _COLUMNS.video_id,
            segments.segment_id == segment_id,
            segments.confirmation == "confirmed",
        ))
        .where(_published_in_course(course_id), _COLUMNS.video_id == video_id)
    )
    with engine.connect() as connection:
        row = connection.execute(statement).one_or_none()
    if row is None:
        raise PositionError(404, "VIDEO_NOT_FOUND")
    if row.segment_id is None:
        raise PositionError(404, "TARGET_NOT_FOUND")
    return _position_seconds(row.start_seconds, row.duration_seconds)


def preview_video_storage_key(engine: Engine, course_id: UUID, video_id: UUID) -> str | None:
    """仅返回本课待审核或已发布的原视频，生成中的草稿不开放预览。"""
    statement = sa.select(_COLUMNS.storage_key).where(
        _COLUMNS.course_id == course_id,
        _COLUMNS.video_id == video_id,
        _COLUMNS.video_status.in_(("pending_review", "published")),
    )
    with engine.connect() as connection:
        return connection.execute(statement).scalar_one_or_none()


def find_upload_receipt(
    engine: Engine, course_id: UUID, uploaded_by: UUID, idempotency_key: str | None,
) -> dict[str, str | UUID | datetime] | None:
    """按课程、上传人和幂等键查找首次上传的回执。"""
    if idempotency_key is None or "\x00" in idempotency_key:
        return None

    statement = _VIDEO_SUMMARY.where(
        _COLUMNS.course_id == course_id,
        _COLUMNS.uploaded_by == uploaded_by,
        _COLUMNS.idempotency_key == idempotency_key,
    )
    with engine.connect() as connection:
        row = connection.execute(statement).mappings().one_or_none()
    return {**row, "video_status": "draft"} if row is not None else None
