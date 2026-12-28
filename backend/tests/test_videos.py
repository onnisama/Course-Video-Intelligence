"""#9 视频表的字段、索引与约束。"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from app import models
from tests.support import add_course, add_user


@pytest.fixture
def video_record(engine):
    teacher = add_user(engine, "fixture-uploader", can_create_course=True)
    course_id = add_course(engine, teacher)
    video_id = uuid4()
    return {
        "video_id": video_id,
        "course_id": course_id,
        "uploaded_by": teacher.id,
        "title": "示例课程视频",
        "original_filename": "lecture.mp4",
        "uploaded_at": datetime(2026, 1, 1, tzinfo=UTC),
        "size_bytes": 2048,
        "media_type": "video/mp4",
        "storage_key": f"{course_id}/{video_id}.mp4",
    }


def test_saves_video_metadata_with_draft_status(engine, video_record):
    with engine.begin() as connection:
        connection.execute(models.videos.insert(), video_record)
        stored = connection.execute(sa.select(models.videos)).mappings().one()

    assert stored["video_status"] == "draft"
    assert stored["video_id"] == video_record["video_id"]
    assert stored["course_id"] == video_record["course_id"]
    assert stored["uploaded_by"] == video_record["uploaded_by"]
    assert stored["storage_key"] == video_record["storage_key"]


def test_video_columns_and_indexes_support_existing_rows_and_upload_keys(engine):
    inspector = sa.inspect(engine)
    assert {column["name"] for column in inspector.get_columns("videos") if column["nullable"]} == {
        "idempotency_key", "duration_seconds", "published_at",
    }
    upload_key_constraints = [
        constraint["column_names"]
        for constraint in inspector.get_unique_constraints("videos")
        if constraint["name"] == "uq_videos_upload_key"
    ]
    assert upload_key_constraints == [["course_id", "uploaded_by", "idempotency_key"]]
    assert any(
        index["column_names"] == ["course_id", "uploaded_at"] for index in inspector.get_indexes("videos")
    )


@pytest.mark.parametrize("video_status", ["pending_review", "published"])
def test_accepts_review_and_publish_status(engine, video_record, video_status):
    with engine.begin() as connection:
        connection.execute(models.videos.insert(), {**video_record, "video_status": video_status})
        assert connection.scalar(sa.select(models.videos.c.video_status)) == video_status


@pytest.mark.parametrize(
    ("field", "value", "constraint"),
    [
        ("video_status", "processing", "ck_videos_video_status"),
        ("size_bytes", 0, "ck_videos_size_bytes_positive"),
        ("size_bytes", -1, "ck_videos_size_bytes_positive"),
        ("duration_seconds", -1, "ck_videos_duration"),
        ("content_version", -1, "ck_videos_content_version"),
    ],
)
def test_rejects_invalid_status_or_size(engine, video_record, field, value, constraint):
    with pytest.raises(IntegrityError, match=constraint), engine.begin() as connection:
        connection.execute(models.videos.insert(), {**video_record, field: value})


@pytest.mark.parametrize("field", ["course_id", "uploaded_by"])
def test_requires_existing_course_and_uploader(engine, video_record, field):
    with pytest.raises(IntegrityError, match="FOREIGN KEY"), engine.begin() as connection:
        connection.execute(models.videos.insert(), {**video_record, field: uuid4()})


def test_storage_key_is_unique_across_video_ids(engine, video_record):
    with engine.begin() as connection:
        connection.execute(models.videos.insert(), video_record)

    with pytest.raises(IntegrityError, match="videos.storage_key"), engine.begin() as connection:
        connection.execute(models.videos.insert(), {**video_record, "video_id": uuid4()})


def test_stores_media_metadata_independently_of_candidate_upload_limits(engine, video_record):
    # 文件名、媒体类型和字节数可随上传策略调整，视频表按实际校验结果记录。
    metadata = {
        **video_record,
        "size_bytes": 1024**3 + 1,
        "media_type": "video/webm",
        "storage_key": f"{video_record['course_id']}/{video_record['video_id']}.webm",
    }
    with engine.begin() as connection:
        connection.execute(models.videos.insert(), metadata)
        stored = connection.execute(sa.select(models.videos.c.media_type, models.videos.c.size_bytes)).one()

    assert stored.media_type == metadata["media_type"]
    assert stored.size_bytes == metadata["size_bytes"]
