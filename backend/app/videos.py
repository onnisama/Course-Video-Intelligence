"""课程视频的元数据查询。"""

from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Engine, RowMapping

from app import models


def list_uploaded_videos(engine: Engine, course_id: UUID) -> list[RowMapping]:
    """返回已通过课程权限校验的目标课程的上传记录。"""
    columns = models.videos.c
    statement = (
        sa.select(
            columns.video_id, columns.course_id, columns.title, columns.original_filename,
            columns.uploaded_at, columns.video_status,
        )
        .where(columns.course_id == course_id)
        .order_by(columns.uploaded_at.desc(), columns.video_id.asc())
    )
    with engine.connect() as connection:
        return list(connection.execute(statement).mappings())
