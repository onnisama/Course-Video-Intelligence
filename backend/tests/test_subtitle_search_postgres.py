"""真实 PostgreSQL 下的字幕检索与上下文查询回归（#28、#30、#33）。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from app import models, subtitle_search
from tests.support import add_course, add_user, add_video

pytestmark = pytest.mark.postgres


def _add_segments(engine, video_id, teacher_id, specs):
    now = datetime(2026, 12, 24, 5, 0, tzinfo=UTC)
    auth_id = uuid4()
    task_id = uuid4()
    segment_ids = []
    with engine.begin() as connection:
        connection.execute(
            models.external_processing_authorizations.insert().values(
                authorization_id=auth_id,
                video_id=video_id,
                confirmed_by=teacher_id,
                confirmed_at=now,
                services=["asr", "llm"],
                data_categories=["audio", "subtitle_text"],
                purpose="subtitle_and_chapter_generation",
            )
        )
        connection.execute(
            models.generation_tasks.insert().values(
                task_id=task_id,
                video_id=video_id,
                attempt_no=1,
                progress="succeeded",
                failure_reason=None,
                authorization_id=auth_id,
                started_at=now,
                finished_at=now + timedelta(minutes=1),
            )
        )
        for index, spec in enumerate(specs, start=1):
            segment_id = spec.get("segment_id", uuid4())
            segment_ids.append(segment_id)
            connection.execute(
                models.subtitle_segments.insert().values(
                    segment_id=segment_id,
                    video_id=video_id,
                    generation_task_id=task_id,
                    sequence_no=spec.get("sequence_no", index),
                    text=spec["text"],
                    start_seconds=Decimal(str(spec["start"])),
                    end_seconds=Decimal(str(spec["end"])),
                    confirmation=spec.get("confirmation", "confirmed"),
                    version=1,
                    updated_at=now,
                )
            )
    return tuple(segment_ids)


def _video(engine, course_id, teacher, *, status="published", title="合成视频"):
    video_id = add_video(engine, course_id, teacher.id, status=status)
    with engine.begin() as connection:
        connection.execute(
            models.videos.update()
            .where(models.videos.c.video_id == video_id)
            .values(title=title, duration_seconds=Decimal("3600"))
        )
    return video_id


def test_postgres_search_matches_literal_case_insensitive_and_context_is_adjacent(postgres_engine):
    engine = postgres_engine
    teacher = add_user(engine, f"pg-search-teacher-{uuid4().hex[:6]}", can_create_course=True)
    course_id = add_course(engine, teacher)
    video_id = _video(engine, course_id, teacher)
    segments = _add_segments(engine, video_id, teacher.id, [
        {"text": "DeepSeek 校正与 100% 进度，字段 a_b，路径 C:\\temp。", "start": 10, "end": 15},
        {"text": "偏微分方程的第二句。", "start": 15, "end": 20},
        {"text": "偏微分方程待审核。", "start": 20, "end": 25, "confirmation": "pending"},
    ])

    for keyword, expected_total, expected_segment, expected_start in (
        ("偏微分方程", 1, segments[1], 15.0),
        ("deepseek", 1, segments[0], 10.0),
        ("DEEPSEEK", 1, segments[0], 10.0),
        ("%", 1, segments[0], 10.0),
        ("_", 1, segments[0], 10.0),
        ("\\", 1, segments[0], 10.0),
        ("不存在", 0, None, None),
    ):
        page = subtitle_search.search_subtitles(engine, course_id, keyword)
        assert page.total == expected_total, keyword
        if expected_total == 1:
            assert page.items[0].segment_id == expected_segment
            assert page.items[0].video_id == video_id
            assert page.items[0].start_seconds == expected_start

    context = subtitle_search.get_subtitle_context(engine, course_id, video_id, segments[0])
    assert [item.segment_id for item in context.items] == [segments[0], segments[1]]
    assert context.items[0].start_seconds == 10.0
    assert context.items[0].end_seconds == 15.0


def test_postgres_search_filters_course_published_confirmed_and_paginates(postgres_engine):
    engine = postgres_engine
    teacher = add_user(engine, f"pg-search-teacher-{uuid4().hex[:6]}", can_create_course=True)
    course_id = add_course(engine, teacher)
    other_course_id = add_course(engine, teacher)
    published = _video(engine, course_id, teacher)
    draft = _video(engine, course_id, teacher, status="draft")
    pending = _video(engine, course_id, teacher, status="pending_review")
    other = _video(engine, other_course_id, teacher)
    _add_segments(engine, published, teacher.id, [
        {"text": "可见命中一。", "start": 0, "end": 5},
        {"text": "可见命中二。", "start": 5, "end": 10},
        {"text": "待确认命中。", "start": 10, "end": 15, "confirmation": "pending"},
    ])
    for video_id in (draft, pending, other):
        _add_segments(engine, video_id, teacher.id, [
            {"text": "不可见命中。", "start": 0, "end": 5},
        ])

    first = subtitle_search.search_subtitles(engine, course_id, "命中", page=1, page_size=1)
    second = subtitle_search.search_subtitles(engine, course_id, "命中", page=2, page_size=1)
    third = subtitle_search.search_subtitles(engine, course_id, "命中", page=3, page_size=1)

    assert first.total == 2
    assert len(first.items) == len(second.items) == 1
    assert third.items == []
    assert {first.items[0].segment_id, second.items[0].segment_id} == {
        item.segment_id
        for item in subtitle_search.search_subtitles(engine, course_id, "命中").items
    }


def test_postgres_context_orders_by_latest_start_and_sequence(postgres_engine):
    engine = postgres_engine
    teacher = add_user(engine, f"pg-search-teacher-{uuid4().hex[:6]}", can_create_course=True)
    course_id = add_course(engine, teacher)
    video_id = _video(engine, course_id, teacher)
    segments = _add_segments(engine, video_id, teacher.id, [
        {"text": "第三十秒。", "start": 30, "end": 35, "sequence_no": 1},
        {"text": "第十秒。", "start": 10, "end": 15, "sequence_no": 2},
        {"text": "第二十秒。", "start": 20, "end": 25, "sequence_no": 3},
    ])

    second = subtitle_search.get_subtitle_context(engine, course_id, video_id, segments[1])
    assert [item.segment_id for item in second.items] == [segments[1], segments[2]]
    first = subtitle_search.get_subtitle_context(engine, course_id, video_id, segments[0])
    assert [item.segment_id for item in first.items] == [segments[2], segments[0]]
