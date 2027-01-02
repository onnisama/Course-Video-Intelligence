"""真实 PostgreSQL 下的字幕检索与上下文查询回归（#28、#30、#33）。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import re
from threading import Event
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import event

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
    assert third.total == 2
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


def test_postgres_context_snapshot_does_not_expose_unpublished_revision(postgres_engine):
    engine = postgres_engine
    teacher = add_user(engine, f"pg-search-teacher-{uuid4().hex[:6]}", can_create_course=True)
    course_id = add_course(engine, teacher)
    video_id = _video(engine, course_id, teacher)
    segments = _add_segments(engine, video_id, teacher.id, [
        {"text": "旧字幕。", "start": 118, "end": 120},
    ])
    paused = Event()
    resume = Event()

    def pause_after_video_select(connection, cursor, statement, parameters, context, executemany):
        normalized = statement.lstrip().upper()
        if normalized.startswith("SELECT") and "FROM VIDEOS" in normalized and not paused.is_set():
            paused.set()
            if not resume.wait(timeout=10):
                raise RuntimeError("等待并发更新超时")

    event.listen(engine, "after_cursor_execute", pause_after_video_select)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                subtitle_search.get_subtitle_context, engine, course_id, video_id, segments[0],
            )
            assert paused.wait(timeout=10)
            with engine.begin() as connection:
                connection.execute(
                    models.videos.update()
                    .where(models.videos.c.video_id == video_id)
                    .values(video_status="pending_review")
                )
                connection.execute(
                    models.subtitle_segments.update()
                    .where(models.subtitle_segments.c.segment_id == segments[0])
                    .values(
                        start_seconds=Decimal("121"), end_seconds=Decimal("123.5"),
                        confirmation="confirmed",
                    )
                )
            resume.set()
            try:
                result = future.result(timeout=10)
            except subtitle_search.SearchError as exc:
                assert (exc.status_code, exc.code) == (404, "VIDEO_NOT_FOUND")
            else:
                assert [item.start_seconds for item in result.items] == [118.0]
    finally:
        resume.set()
        event.remove(engine, "after_cursor_execute", pause_after_video_select)


def test_postgres_search_total_and_page_share_snapshot(postgres_engine):
    engine = postgres_engine
    teacher = add_user(engine, f"pg-search-teacher-{uuid4().hex[:6]}", can_create_course=True)
    course_id = add_course(engine, teacher)
    video_id = _video(engine, course_id, teacher)
    segments = _add_segments(engine, video_id, teacher.id, [
        {"text": "命中关键词。", "start": 118, "end": 120},
    ])
    paused = Event()
    resume = Event()

    def pause_after_count(connection, cursor, statement, parameters, context, executemany):
        normalized = statement.lstrip().upper()
        if "COUNT(" in normalized and "SUBTITLE_SEGMENTS" in normalized and not paused.is_set():
            paused.set()
            if not resume.wait(timeout=10):
                raise RuntimeError("等待并发更新超时")

    event.listen(engine, "after_cursor_execute", pause_after_count)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                subtitle_search.search_subtitles, engine, course_id, "命中关键词",
            )
            assert paused.wait(timeout=10)
            with engine.begin() as connection:
                connection.execute(
                    models.videos.update()
                    .where(models.videos.c.video_id == video_id)
                    .values(video_status="pending_review")
                )
                connection.execute(
                    models.subtitle_segments.update()
                    .where(models.subtitle_segments.c.segment_id == segments[0])
                    .values(confirmation="pending")
                )
            resume.set()
            page = future.result(timeout=10)
    finally:
        resume.set()
        event.remove(engine, "after_cursor_execute", pause_after_count)

    assert page.total == 1
    assert len(page.items) == 1
    assert page.items[0].segment_id == segments[0]
    assert page.items[0].start_seconds == 118.0


def _plan_uses_index(plan_node: dict, index_name: str) -> bool:
    if plan_node.get("Index Name") == index_name:
        return True
    return any(_plan_uses_index(child, index_name) for child in plan_node.get("Plans", ()))


def test_postgres_trgm_index_definition_and_query_plan(postgres_engine):
    engine = postgres_engine
    with engine.connect() as connection:
        indexdef = connection.execute(
            sa.text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE schemaname = current_schema() "
                "AND tablename = 'subtitle_segments' "
                "AND indexname = 'ix_subtitle_segments_text_trgm'"
            )
        ).scalar_one_or_none()
    assert indexdef is not None
    lowered = indexdef.lower()
    assert "using gin" in lowered
    assert "gin_trgm_ops" in lowered
    assert "confirmation = 'confirmed'" in lowered
    assert re.search(r"fastupdate\s*=\s*'?off'?", lowered) is not None

    teacher = add_user(engine, f"pg-trgm-teacher-{uuid4().hex[:6]}", can_create_course=True)
    course_id = add_course(engine, teacher)
    video_ids = [add_video(engine, course_id, teacher.id, status="published") for _ in range(16)]
    now = datetime(2026, 12, 24, 5, 0, tzinfo=UTC)
    base_texts = (
        "本节继续讲解分布式存储中的日志复制机制，强调节点故障后的状态机顺序一致性。",
        "在工程实践中我们需要先通过定量基准定位热点函数，再决定索引与缓存策略。",
        "当遇到负样本干扰（例如 DeepSeekX1000 或 DeepSeek-100分 标记）时按字面量过滤。",
    )
    rows = []
    with engine.begin() as connection:
        for video_index, video_id in enumerate(video_ids):
            auth_id = uuid4()
            task_id = uuid4()
            connection.execute(
                models.videos.update()
                .where(models.videos.c.video_id == video_id)
                .values(title=f"合成视频 {video_index + 1}", duration_seconds=Decimal("3600"))
            )
            connection.execute(
                models.external_processing_authorizations.insert().values(
                    authorization_id=auth_id,
                    video_id=video_id,
                    confirmed_by=teacher.id,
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
            for seq in range(1, 626):
                text = f"第{video_index:02d}讲第{seq:03d}段：{base_texts[(video_index + seq) % len(base_texts)]}"
                if video_index in (0, 5) and seq == 17:
                    text += "考点精讲：拉格朗日乘数法在约束优化中的应用。"
                elif video_index in (1, 6, 11) and seq == 50:
                    text += "模型日志标记 DeepSeek_100% 完成校对。"
                elif video_index == 2 and seq == 80:
                    text += "特殊字面量 path C:\\temp\\demo。"
                rows.append({
                    "segment_id": uuid4(),
                    "video_id": video_id,
                    "generation_task_id": task_id,
                    "sequence_no": seq,
                    "text": text,
                    "start_seconds": Decimal(str((seq - 1) * 2)),
                    "end_seconds": Decimal(str(seq * 2)),
                    "confirmation": "confirmed",
                    "version": 1,
                    "updated_at": now,
                })
        connection.execute(models.subtitle_segments.insert(), rows)
        connection.execute(sa.text("ANALYZE subtitle_segments"))
        connection.execute(sa.text("ANALYZE videos"))

    for keyword, expected_total in (
        ("拉格朗日乘数法", 2),
        ("deepseek_100%", 3),
        ("量子纠缠不存在词", 0),
        ("C:\\temp\\", 1),
        ("%", 3),
        ("_", 3),
    ):
        page = subtitle_search.search_subtitles(engine, course_id, keyword)
        assert page.total == expected_total, keyword

    captured: list[tuple[str, object]] = []

    def capture(_conn, _cursor, statement, parameters, _context, _executemany):
        if "search_hits" in statement:
            captured.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", capture)
    try:
        for keyword in ("拉格朗日乘数法", "deepseek_100%", "量子纠缠不存在词"):
            subtitle_search.search_subtitles(engine, course_id, keyword)
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert len(captured) == 3
    # 写入与 M-05 同规模（16 × 625 = 10,000 条）数据后，在默认规划器设置下
    # 连续执行 6 次覆盖 psycopg prepare_threshold=5 升级路径，核验第 1 次与第 6 次均命中 GIN 索引。
    raw = engine.raw_connection()
    try:
        raw.driver_connection.prepare_threshold = 5
        with raw.cursor() as cursor:
            for statement, parameters in captured:
                for run_no in range(1, 7):
                    cursor.execute("EXPLAIN (FORMAT JSON) " + statement, parameters)
                    plan_doc = cursor.fetchone()[0]
                    if run_no in (1, 6):
                        assert _plan_uses_index(plan_doc[0]["Plan"], "ix_subtitle_segments_text_trgm"), (
                            run_no,
                            parameters,
                        )
    finally:
        raw.close()
