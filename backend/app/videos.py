"""课程视频的元数据查询。"""

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Engine, RowMapping

from app import models

_COLUMNS = models.videos.c
_VIDEO_SUMMARY = sa.select(
    _COLUMNS.video_id, _COLUMNS.course_id, _COLUMNS.title, _COLUMNS.original_filename,
    _COLUMNS.uploaded_at, _COLUMNS.video_status,
)


def list_uploaded_videos(engine: Engine, course_id: UUID) -> list[RowMapping]:
    """返回已通过课程权限校验的目标课程的上传记录。"""
    statement = _VIDEO_SUMMARY.where(_COLUMNS.course_id == course_id).order_by(
        _COLUMNS.uploaded_at.desc(), _COLUMNS.video_id.asc(),
    )
    with engine.connect() as connection:
        return list(connection.execute(statement).mappings())


def find_upload_receipt(
    engine: Engine, course_id: UUID, uploaded_by: UUID, idempotency_key: str | None,
) -> dict[str, str | UUID | datetime] | None:
    """按课程、上传人和幂等键查找首次上传的回执。"""
    if idempotency_key is None:
        return None

    statement = _VIDEO_SUMMARY.where(
        _COLUMNS.course_id == course_id,
        _COLUMNS.uploaded_by == uploaded_by,
        _COLUMNS.idempotency_key == idempotency_key,
    )
    with engine.connect() as connection:
        row = connection.execute(statement).mappings().one_or_none()
    return {**row, "video_status": "draft"} if row is not None else None
