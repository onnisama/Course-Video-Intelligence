"""在隔离数据库构造 #33（NFR-SRC-01）压测数据集 M-05 并导出预期真值清单。

数据规格严格对齐 SRS §5.1 与测试计划 §6.2：
- 1 门检索目标课程：16 个各 95 分钟（5700.0 s）的已发布视频，每个视频 625 条连续不重叠的
  已确认合成字幕片段，总计 10,000 条已确认字幕（每视频另配 1 个已确认章节）。
- 隔离干扰数据：
  - 目标课程内 1 个草稿（draft）视频（含未确认字幕与专属干扰词）；
  - 目标课程内 1 个待审核（pending_review）视频（同时含未确认与已确认字幕及专属干扰词）；
  - 对照课程 B 内 2 个已发布（published）视频（含已确认字幕、全部命中词及跨课程专属干扰词）。
- 20 个已获目标课程 student 权限的独立测试学生账号（perf_student_01..20）及 1 个教师账号。
- 固定 10 个非空关键词（5 个覆盖不同命中规模及大小写/LIKE 特殊字符转义 + 5 个无命中含三类隔离陷阱），
  通过后端真实检索函数核验并导出预期 total 与首页结果到 JSON 清单（不含任何明文密码）。

安全边界：
- 仅用于隔离压测环境，无条件拒绝共享联调端口（18081/28081）及常规/演示数据库名。
- 非 SQLite 且非回环主机须显式传入 --allow-non-loopback。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
from uuid import NAMESPACE_URL, UUID, uuid5

import sqlalchemy as sa
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app import auth, courses, models, permissions, subtitle_search
from app.courses import CourseRole
from app.database import load_settings

DATASET_ID = "M-05"
TARGET_VIDEO_COUNT = 16
VIDEO_DURATION_SECONDS = Decimal("5700.00")
SEGMENTS_PER_VIDEO = 625
SEGMENT_DURATION_SECONDS = Decimal("9.12")
TOTAL_PUBLISHED_SEGMENTS = TARGET_VIDEO_COUNT * SEGMENTS_PER_VIDEO
STUDENT_COUNT = 20
DEFAULT_PAGE_SIZE = 20

PASSWORD_ENV_PRIMARY = "PERF_TEST_PASSWORD"
PASSWORD_ENV_FALLBACK = "SEED_TEST_PASSWORD"

_BLOCKED_PORTS = frozenset({18081, 28081})
_BLOCKED_DB_NAMES = frozenset({"course_video", "course_video_integration", "course_qq_demo"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_FULL_SERVICES = ["asr", "llm"]
_FULL_CATEGORIES = ["audio", "subtitle_text"]
_FULL_RECIPIENTS = {"asr": "bailian", "llm": "tongji"}
_PURPOSE = "subtitle_and_chapter_generation"
_BASE_TIMESTAMP = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)

TEACHER_USERNAME = "perf_teacher_01"
STUDENT_USERNAMES: tuple[str, ...] = tuple(f"perf_student_{i:02d}" for i in range(1, STUDENT_COUNT + 1))

TARGET_COURSE_TITLE = "软件工程与系统性能课程（M-05 压测目标课）"
INTERFERENCE_COURSE_TITLE = "跨课程隔离对照课程（M-05 干扰课）"


@dataclass(frozen=True)
class QuerySpec:
    index: int
    keyword: str
    category: str
    description: str
    expected_total: int


QUERY_SPECS: tuple[QuerySpec, ...] = (
    QuerySpec(0, "拉格朗日乘数法", "hit_tiny", "极小命中规模（< 1 页）", 8),
    QuerySpec(1, "事务隔离级别", "hit_one_page", "单页边界命中规模（= 20 条）", 20),
    QuerySpec(2, "边界值等价类", "hit_medium", "中等命中规模（每视频 10 条 × 16）", 160),
    QuerySpec(3, "时间复杂度", "hit_high", "高频命中规模（每视频 100 条 × 16）", 1600),
    QuerySpec(4, "deepseek_100%", "hit_case_and_escape", "大小写不敏感与 LIKE 特殊字符 _/% 转义", 48),
    QuerySpec(5, "未发布草稿专属词", "miss_draft_only", "仅存在于目标课 draft 视频（隔离验证）", 0),
    QuerySpec(6, "待审核回退专属词", "miss_pending_review_only", "仅存在于目标课 pending_review 视频（隔离验证）", 0),
    QuerySpec(7, "跨课程隔离专属词", "miss_other_course_only", "仅存在于对照课程已发布视频（跨课隔离验证）", 0),
    QuerySpec(8, "量子纠缠不存在词", "miss_absent", "全库不存在的纯无命中词", 0),
    QuerySpec(9, "不存在_通配%转义\\", "miss_escape_absent", "含 _/%/\\ 通配与转义字符的无命中词", 0),
)

# 仅使用不含下划线、百分号、反斜杠及上述 10 个关键词的合成课程讲稿模板，贴近真实课堂字幕长度。
_BASE_SENTENCES: tuple[str, ...] = (
    "本节继续讲解分布式存储中的日志复制机制，强调状态机在节点故障重启后的顺序一致性要求。",
    "在工程实践里，我们需要先通过定量基准定位热点函数，再决定是否调整数据结构与缓存策略。",
    "当系统处理大批量异步任务时，应明确幂等键与状态转移前置条件，避免重复写入污染主表。",
    "课堂案例展示了如何将复杂需求拆分为可验证的验收标准，并建立自动化回归测试矩阵。",
    "数据库执行计划能够直观反映扫描方式与缓冲区命中情况，帮助团队判断索引带来的读写权衡。",
    "关于前后端接口契约，错误码与响应头约定应当统一，防止调用方在故障降级时误判状态。",
    "请大家注意观察实验曲线在并发上升后的拐点，区分网络往返延迟与服务端排队开销。",
    "这部分内容结合真实教学场景说明权限校验必须落在服务端，客户端界面隐藏不能替代安全边界。",
    "在设计多阶段处理流水线时，把临时文件清理与事务提交边界分开管理可以显著降低故障残留。",
    "回顾上一讲推导的收敛条件，若步长选取过大则迭代过程会出现振荡，需要配合正则项约束。",
    "实验报告应完整记录硬件规格、软件版本、脚本参数与原始观测样本，确保同行可以独立复现。",
    "当遇到负样本干扰（例如 DeepSeekX1000 或 DeepSeek-100分 标记）时，检索过滤必须严格按字面量执行。",
)

_TINY_VIDEOS = frozenset(range(8))
_TINY_SEQ = 17
_ONE_PAGE_PRIMARY_SEQ = 41
_ONE_PAGE_EXTRA_VIDEOS = frozenset(range(4))
_ONE_PAGE_EXTRA_SEQ = 321
_MEDIUM_SEQS = frozenset(range(25, 625, 60))  # 10 segments per video -> 160
_HIGH_SEQS = frozenset(range(5, 605, 6))      # 100 segments per video -> 1600
_ESCAPE_SEQS = frozenset({111, 311, 511})     # 3 segments per video -> 48
_ESCAPE_VARIANTS = ("DeepSeek_100%", "DEEPSEEK_100%", "deepseek_100%")


def _det_uuid(key: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"coursemind:perf:m05:{key}")


def _iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def build_published_video_segments(video_index: int) -> list[tuple[int, str, Decimal, Decimal]]:
    """为目标课第 video_index（0..15）个已发布视频生成 625 条确定性字幕片段。"""
    if not 0 <= video_index < TARGET_VIDEO_COUNT:
        raise ValueError(f"video_index 超出范围：{video_index}")

    rows: list[tuple[int, str, Decimal, Decimal]] = []
    for seq in range(1, SEGMENTS_PER_VIDEO + 1):
        start = SEGMENT_DURATION_SECONDS * (seq - 1)
        end = SEGMENT_DURATION_SECONDS * seq
        base = _BASE_SENTENCES[(video_index * 31 + seq) % len(_BASE_SENTENCES)]
        tags: list[str] = []
        if video_index in _TINY_VIDEOS and seq == _TINY_SEQ:
            tags.append("考点精讲：拉格朗日乘数法在约束优化中的应用。")
        if seq == _ONE_PAGE_PRIMARY_SEQ or (video_index in _ONE_PAGE_EXTRA_VIDEOS and seq == _ONE_PAGE_EXTRA_SEQ):
            tags.append("数据库并发控制重点分析事务隔离级别与快照读差异。")
        if seq in _MEDIUM_SEQS:
            tags.append("黑盒测试设计常结合边界值等价类构造核心用例。")
        if seq in _HIGH_SEQS:
            tags.append("算法评审阶段需重点估算最坏情况下的时间复杂度。")
        if seq in _ESCAPE_SEQS:
            variant = _ESCAPE_VARIANTS[(video_index + seq) % len(_ESCAPE_VARIANTS)]
            tags.append(f"模型流水线日志标记 {variant} 完成校对。")

        prefix = f"第{video_index + 1:02d}讲片段{seq:03d}："
        text = prefix + base + ("".join(tags) if tags else "")
        rows.append((seq, text, start, end))
    return rows


def verify_generator_invariants() -> dict[str, int]:
    """在内存侧核验 M-05 10,000 条已发布字幕的精确条数、时间戳边界与 10 词命中数。"""
    counts = {spec.keyword: 0 for spec in QUERY_SPECS}
    total_segments = 0

    for video_index in range(TARGET_VIDEO_COUNT):
        segments = build_published_video_segments(video_index)
        assert len(segments) == SEGMENTS_PER_VIDEO
        prev_end = Decimal("0.00")
        for expected_seq, (seq, text, start, end) in enumerate(segments, start=1):
            assert seq == expected_seq
            assert start == prev_end
            assert Decimal("0") <= start < end <= VIDEO_DURATION_SECONDS
            prev_end = end
            lowered = text.lower()
            for spec in QUERY_SPECS:
                if spec.keyword.lower() in lowered:
                    counts[spec.keyword] += 1
        assert prev_end == VIDEO_DURATION_SECONDS
        total_segments += len(segments)

    assert total_segments == TOTAL_PUBLISHED_SEGMENTS
    for spec in QUERY_SPECS:
        assert counts[spec.keyword] == spec.expected_total, (
            f"关键词 {spec.keyword!r} 生成命中数 {counts[spec.keyword]} 与预期 {spec.expected_total} 不符"
        )
    return counts


def _resolve_target_url(raw_url: str | None) -> URL:
    if raw_url is not None:
        return make_url(raw_url)
    settings = load_settings()
    password = settings.get("POSTGRES_PASSWORD")
    if not password:
        raise ValueError("请通过 --database-url 指定隔离库，或设置 POSTGRES_PASSWORD。")
    raw_port = settings.get("POSTGRES_PORT") or "5432"
    try:
        port = int(raw_port)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise ValueError("POSTGRES_PORT 必须是 1 到 65535 的整数。") from None
    return URL.create(
        "postgresql+psycopg",
        username=settings.get("POSTGRES_USER") or "course_perf",
        password=password,
        host=settings.get("POSTGRES_HOST") or "127.0.0.1",
        port=port,
        database=settings.get("POSTGRES_DB") or "course_perf",
    )


def validate_isolated_target(url: URL, *, allow_non_loopback: bool = False) -> None:
    """拦截共享环境端口、常规/演示库名与未显式确认的非回环数据库主机。"""
    if url.get_backend_name() == "sqlite":
        return
    if url.port in _BLOCKED_PORTS:
        raise ValueError(f"拒绝连接共享环境端口 {url.port}。")
    db_name = (url.database or "").strip().lower()
    if db_name in _BLOCKED_DB_NAMES:
        raise ValueError(f"拒绝向非压测专用数据库 {url.database!r} 写入 M-05 压测数据。")
    host = (url.host or "").lower()
    if host not in _LOOPBACK_HOSTS and not allow_non_loopback:
        raise ValueError(
            f"目标数据库主机 {url.host!r} 不是回环地址；若确为隔离压测栈请显式传入 --allow-non-loopback。"
        )


def resolve_test_password(cli_password: str | None = None) -> str:
    if cli_password is not None:
        password = cli_password
    else:
        settings = load_settings()
        password = (
            os.environ.get(PASSWORD_ENV_PRIMARY)
            or os.environ.get(PASSWORD_ENV_FALLBACK)
            or settings.get(PASSWORD_ENV_PRIMARY)
            or settings.get(PASSWORD_ENV_FALLBACK)
        )
    if not password:
        raise ValueError(f"请通过环境变量 {PASSWORD_ENV_PRIMARY}（或 {PASSWORD_ENV_FALLBACK}）提供隔离测试密码。")
    if not 1 <= len(password) <= auth.PASSWORD_MAX_LENGTH:
        raise ValueError(f"测试密码长度应在 1 到 {auth.PASSWORD_MAX_LENGTH} 个字符之间。")
    return password


def _insert_video_with_segments(
    connection: sa.Connection,
    *,
    video_key: str,
    course_id: UUID,
    teacher_id: UUID,
    title: str,
    original_filename: str,
    video_status: str,
    task_progress: str,
    segments: list[tuple[int, str, Decimal, Decimal, str]],
    chapter_title: str,
    chapter_summary: str,
    chapter_confirmation: str,
    uploaded_at: datetime,
    failure_reason: str | None = None,
) -> UUID:
    video_id = _det_uuid(f"video:{video_key}")
    auth_id = _det_uuid(f"auth:{video_key}")
    task_id = _det_uuid(f"task:{video_key}")
    storage_key = f"{course_id}/{video_id}.mp4"
    published_at = uploaded_at + timedelta(minutes=20) if video_status == "published" else None

    connection.execute(
        models.videos.insert().values(
            video_id=video_id,
            course_id=course_id,
            uploaded_by=teacher_id,
            title=title,
            original_filename=original_filename,
            uploaded_at=uploaded_at,
            video_status=video_status,
            size_bytes=524_288_000,
            media_type="video/mp4",
            storage_key=storage_key,
            duration_seconds=VIDEO_DURATION_SECONDS,
            published_at=published_at,
            content_version=1 if video_status == "published" else 0,
        )
    )
    connection.execute(
        models.external_processing_authorizations.insert().values(
            authorization_id=auth_id,
            video_id=video_id,
            confirmed_by=teacher_id,
            confirmed_at=uploaded_at + timedelta(minutes=1),
            services=_FULL_SERVICES,
            data_categories=_FULL_CATEGORIES,
            recipients=_FULL_RECIPIENTS,
            purpose=_PURPOSE,
            valid_until=uploaded_at + timedelta(days=30),
        )
    )
    if task_progress == "failed":
        if not failure_reason or not failure_reason.strip():
            raise ValueError("task_progress='failed' 时必须提供非空 failure_reason。")
        finished_at: datetime | None = uploaded_at + timedelta(minutes=12)
        stored_failure_reason: str | None = failure_reason
    elif task_progress == "succeeded":
        finished_at = uploaded_at + timedelta(minutes=12)
        stored_failure_reason = None
    else:
        finished_at = None
        stored_failure_reason = None

    connection.execute(
        models.generation_tasks.insert().values(
            task_id=task_id,
            video_id=video_id,
            attempt_no=1,
            progress=task_progress,
            failure_reason=stored_failure_reason,
            authorization_id=auth_id,
            started_at=uploaded_at + timedelta(minutes=2),
            finished_at=finished_at,
        )
    )

    seg_payload = [
        {
            "segment_id": _det_uuid(f"seg:{video_key}:{seq:04d}"),
            "video_id": video_id,
            "generation_task_id": task_id,
            "sequence_no": seq,
            "text": text,
            "start_seconds": start,
            "end_seconds": end,
            "confirmation": confirmation,
            "version": 1,
            "updated_at": uploaded_at + timedelta(minutes=15),
        }
        for seq, text, start, end, confirmation in segments
    ]
    connection.execute(models.subtitle_segments.insert(), seg_payload)

    connection.execute(
        models.chapters.insert().values(
            chapter_id=_det_uuid(f"chapter:{video_key}:0001"),
            video_id=video_id,
            generation_task_id=task_id,
            sequence_no=1,
            title=chapter_title,
            summary=chapter_summary,
            start_seconds=Decimal("0.00"),
            end_seconds=VIDEO_DURATION_SECONDS,
            confirmation=chapter_confirmation,
            version=1,
            updated_at=uploaded_at + timedelta(minutes=15),
        )
    )

    if video_status == "published":
        assert published_at is not None
        connection.execute(
            models.review_submissions.insert().values(
                submission_id=_det_uuid(f"submission:{video_key}"),
                video_id=video_id,
                submitted_by=teacher_id,
                submitted_at=uploaded_at + timedelta(minutes=18),
            )
        )
        connection.execute(
            models.revision_logs.insert().values(
                revision_id=_det_uuid(f"publish_log:{video_key}"),
                video_id=video_id,
                action="publish",
                operator_id=teacher_id,
                old_value={"video_status": "pending_review", "published_at": None},
                new_value={"video_status": "published", "published_at": _iso_utc(published_at)},
                operated_at=published_at,
            )
        )

    return video_id


def _build_interference_segments(exclusive_keyword: str, count: int, *, mix_confirmed: bool) -> list[tuple[int, str, Decimal, Decimal, str]]:
    """构造同时含专属干扰词与 5 个命中词的干扰字幕，用于验证隔离过滤绝不泄露。"""
    hitting = ("拉格朗日乘数法", "事务隔离级别", "边界值等价类", "时间复杂度", "DeepSeek_100%")
    rows: list[tuple[int, str, Decimal, Decimal, str]] = []
    for seq in range(1, count + 1):
        start = SEGMENT_DURATION_SECONDS * (seq - 1)
        end = SEGMENT_DURATION_SECONDS * seq
        hit = hitting[(seq - 1) % len(hitting)]
        confirmation = "confirmed" if (mix_confirmed and seq % 2 == 0) else "pending"
        text = f"干扰字幕第{seq:03d}条：{exclusive_keyword}，并附带测试命中词 {hit}，不应对目标课检索可见。"
        rows.append((seq, text, start, end, confirmation))
    return rows


def export_manifest(engine: Engine) -> dict[str, object]:
    """从已写入的 M-05 隔离库读取并核验 10 个固定关键词的预期真值，导出 JSON 清单。"""
    with engine.connect() as connection:
        target_course = connection.execute(
            sa.select(models.courses.c.id, models.courses.c.title).where(
                models.courses.c.title == TARGET_COURSE_TITLE
            )
        ).mappings().one_or_none()
        if target_course is None:
            raise ValueError("未找到 M-05 压测目标课程，请先执行造数。")
        interference_course = connection.execute(
            sa.select(models.courses.c.id, models.courses.c.title).where(
                models.courses.c.title == INTERFERENCE_COURSE_TITLE
            )
        ).mappings().one_or_none()
        if interference_course is None:
            raise ValueError("未找到 M-05 跨课程干扰对照课程，请先执行造数。")

        target_course_id: UUID = target_course["id"]
        interference_course_id: UUID = interference_course["id"]

        target_published_videos = connection.execute(
            sa.select(models.videos.c.video_id, models.videos.c.title)
            .where(
                models.videos.c.course_id == target_course_id,
                models.videos.c.video_status == "published",
            )
            .order_by(models.videos.c.video_id.asc())
        ).mappings().all()

        published_confirmed_count = connection.execute(
            sa.select(sa.func.count())
            .select_from(
                models.subtitle_segments.join(
                    models.videos, models.videos.c.video_id == models.subtitle_segments.c.video_id
                )
            )
            .where(
                models.videos.c.course_id == target_course_id,
                models.videos.c.video_status == "published",
                models.subtitle_segments.c.confirmation == "confirmed",
            )
        ).scalar_one()

        total_segments_in_db = connection.execute(
            sa.select(sa.func.count()).select_from(models.subtitle_segments)
        ).scalar_one()

        video_counts = {
            (str(row["course_id"]), row["video_status"]): int(row["cnt"])
            for row in connection.execute(
                sa.select(
                    models.videos.c.course_id,
                    models.videos.c.video_status,
                    sa.func.count().label("cnt"),
                )
                .where(models.videos.c.course_id.in_((target_course_id, interference_course_id)))
                .group_by(models.videos.c.course_id, models.videos.c.video_status)
            ).mappings()
        }
        segment_counts = {
            (str(row["course_id"]), row["video_status"]): int(row["cnt"])
            for row in connection.execute(
                sa.select(
                    models.videos.c.course_id,
                    models.videos.c.video_status,
                    sa.func.count().label("cnt"),
                )
                .select_from(
                    models.subtitle_segments.join(
                        models.videos, models.videos.c.video_id == models.subtitle_segments.c.video_id
                    )
                )
                .where(models.videos.c.course_id.in_((target_course_id, interference_course_id)))
                .group_by(models.videos.c.course_id, models.videos.c.video_status)
            ).mappings()
        }
        interference_summary = {
            "target_course_draft_videos": video_counts.get((str(target_course_id), "draft"), 0),
            "target_course_draft_segments": segment_counts.get((str(target_course_id), "draft"), 0),
            "target_course_pending_review_videos": video_counts.get((str(target_course_id), "pending_review"), 0),
            "target_course_pending_review_segments": segment_counts.get((str(target_course_id), "pending_review"), 0),
            "other_course_published_videos": video_counts.get((str(interference_course_id), "published"), 0),
            "other_course_published_segments": segment_counts.get((str(interference_course_id), "published"), 0),
        }

        students = connection.execute(
            sa.select(models.users.c.username)
            .join(models.course_members, models.course_members.c.user_id == models.users.c.id)
            .where(
                models.course_members.c.course_id == target_course_id,
                models.course_members.c.role == CourseRole.STUDENT.value,
                models.users.c.username.in_(STUDENT_USERNAMES),
            )
            .order_by(models.users.c.username.asc())
        ).scalars().all()

    if len(target_published_videos) != TARGET_VIDEO_COUNT:
        raise ValueError(f"目标课已发布视频数异常：期望 {TARGET_VIDEO_COUNT}，实际 {len(target_published_videos)}。")
    if published_confirmed_count != TOTAL_PUBLISHED_SEGMENTS:
        raise ValueError(
            f"目标课已发布已确认字幕数异常：期望 {TOTAL_PUBLISHED_SEGMENTS}，实际 {published_confirmed_count}。"
        )
    if len(students) != STUDENT_COUNT:
        raise ValueError(f"目标课压测学生账号数异常：期望 {STUDENT_COUNT}，实际 {len(students)}。")

    queries: list[dict[str, object]] = []
    for spec in QUERY_SPECS:
        page = subtitle_search.search_subtitles(
            engine, target_course_id, spec.keyword, page=1, page_size=DEFAULT_PAGE_SIZE,
        )
        if page.total != spec.expected_total:
            raise ValueError(
                f"关键词 {spec.keyword!r} 数据库实查 total={page.total} 与预期 {spec.expected_total} 不一致。"
            )
        expected_len = min(spec.expected_total, DEFAULT_PAGE_SIZE)
        if len(page.items) != expected_len:
            raise ValueError(
                f"关键词 {spec.keyword!r} 首页条数={len(page.items)} 与预期 {expected_len} 不一致。"
            )
        queries.append({
            "index": spec.index,
            "keyword": spec.keyword,
            "category": spec.category,
            "description": spec.description,
            "page": 1,
            "page_size": DEFAULT_PAGE_SIZE,
            "expected_total": page.total,
            "expected_items": [
                {
                    "video_id": str(item.video_id),
                    "video_title": item.video_title,
                    "segment_id": str(item.segment_id),
                    "text": item.text,
                    "start_seconds": item.start_seconds,
                }
                for item in page.items
            ],
        })

    settings = load_settings()
    return {
        "dataset_id": DATASET_ID,
        "generated_at_utc": _iso_utc(datetime.now(UTC)),
        "cookie_name": settings.get("AUTH_COOKIE_NAME") or "coursemind_session",
        "dataset_spec": {
            "published_video_count": TARGET_VIDEO_COUNT,
            "video_duration_seconds": float(VIDEO_DURATION_SECONDS),
            "segments_per_video": SEGMENTS_PER_VIDEO,
            "segment_duration_seconds": float(SEGMENT_DURATION_SECONDS),
            "published_confirmed_segment_count": int(published_confirmed_count),
            "total_segment_count_with_interference": int(total_segments_in_db),
            "interference_summary": interference_summary,
            "generation_method": (
                "Deterministic UUID5 entities and synthetic Chinese/English lecture sentences; "
                "16 published 95-min videos x 625 non-overlapping 9.12s segments = 10,000 confirmed segments; "
                "plus draft, pending_review, and cross-course published interference segments."
            ),
        },
        "target_course": {
            "course_id": str(target_course_id),
            "title": target_course["title"],
            "published_video_ids": [str(row["video_id"]) for row in target_published_videos],
        },
        "interference_course": {
            "course_id": str(interference_course_id),
            "title": interference_course["title"],
        },
        "teacher": TEACHER_USERNAME,
        "students": list(students),
        "queries": queries,
    }


def seed_m05(engine: Engine, *, password: str) -> dict[str, object]:
    """在单事务内原子写入 M-05 数据集，提交后通过真实检索查询导出并校验真值清单。"""
    if not 1 <= len(password) <= auth.PASSWORD_MAX_LENGTH:
        raise ValueError(f"测试密码长度应在 1 到 {auth.PASSWORD_MAX_LENGTH} 个字符之间。")
    verify_generator_invariants()

    all_usernames = (TEACHER_USERNAME, *STUDENT_USERNAMES)
    with engine.begin() as connection:
        existing = connection.execute(
            sa.select(models.users.c.username).where(models.users.c.username.in_(all_usernames))
        ).scalars().all()
        if existing:
            raise ValueError(
                f"隔离库中已存在压测账号（例如 {sorted(existing)[0]}）；如需复用现有数据导出清单，请传 --export-manifest-only。"
            )

        teacher = auth._create_account(connection, TEACHER_USERNAME, password)
        permissions._grant_creation(connection, teacher.id)
        students = tuple(auth._create_account(connection, name, password) for name in STUDENT_USERNAMES)

        target_course_id = _det_uuid("course:target")
        other_course_id = _det_uuid("course:interference")
        connection.execute(
            models.courses.insert(),
            [
                {
                    "id": target_course_id,
                    "title": TARGET_COURSE_TITLE,
                    "created_by": teacher.id,
                    "created_at": _BASE_TIMESTAMP,
                    "updated_at": _BASE_TIMESTAMP,
                },
                {
                    "id": other_course_id,
                    "title": INTERFERENCE_COURSE_TITLE,
                    "created_by": teacher.id,
                    "created_at": _BASE_TIMESTAMP,
                    "updated_at": _BASE_TIMESTAMP,
                },
            ],
        )
        member_rows = [
            {
                "id": _det_uuid("member:target:teacher"),
                "course_id": target_course_id,
                "user_id": teacher.id,
                "role": CourseRole.TEACHER.value,
                "granted_by": teacher.id,
                "created_at": _BASE_TIMESTAMP,
                "updated_at": _BASE_TIMESTAMP,
            },
            {
                "id": _det_uuid("member:other:teacher"),
                "course_id": other_course_id,
                "user_id": teacher.id,
                "role": CourseRole.TEACHER.value,
                "granted_by": teacher.id,
                "created_at": _BASE_TIMESTAMP,
                "updated_at": _BASE_TIMESTAMP,
            },
        ]
        for idx, student in enumerate(students, start=1):
            member_rows.append({
                "id": _det_uuid(f"member:target:student:{idx:02d}"),
                "course_id": target_course_id,
                "user_id": student.id,
                "role": CourseRole.STUDENT.value,
                "granted_by": teacher.id,
                "created_at": _BASE_TIMESTAMP,
                "updated_at": _BASE_TIMESTAMP,
            })
        connection.execute(models.course_members.insert(), member_rows)

        # 1. 目标课程 16 个已发布 95 分钟视频，总计 10,000 条已确认字幕
        for video_index in range(TARGET_VIDEO_COUNT):
            uploaded_at = _BASE_TIMESTAMP + timedelta(hours=video_index + 1)
            raw_segments = build_published_video_segments(video_index)
            segments = [(seq, text, start, end, "confirmed") for seq, text, start, end in raw_segments]
            _insert_video_with_segments(
                connection,
                video_key=f"target-pub-{video_index + 1:02d}",
                course_id=target_course_id,
                teacher_id=teacher.id,
                title=f"第 {video_index + 1:02d} 讲：系统工程与算法分析（95 分钟）",
                original_filename=f"m05-lecture-{video_index + 1:02d}.mp4",
                video_status="published",
                task_progress="succeeded",
                segments=segments,
                chapter_title=f"第 {video_index + 1:02d} 讲完整章节",
                chapter_summary=f"第 {video_index + 1:02d} 讲 95 分钟课程核心内容摘要（M-05 合成数据）。",
                chapter_confirmation="confirmed",
                uploaded_at=uploaded_at,
            )

        # 2. 目标课程干扰视频 A：draft（20 条 pending 字幕，含草稿专属词及 5 个命中词）
        # 不能设为 processing：recover_processing_tasks 会扫描含完整批次的 processing 任务并将其推进为 pending_review / succeeded。
        _insert_video_with_segments(
            connection,
            video_key="target-draft-01",
            course_id=target_course_id,
            teacher_id=teacher.id,
            title="未发布草稿干扰视频（不应被检索）",
            original_filename="m05-interference-draft.mp4",
            video_status="draft",
            task_progress="failed",
            failure_reason="压测草稿干扰样本（保持 draft 状态，不触发恢复扫描）",
            segments=_build_interference_segments("未发布草稿专属词", 20, mix_confirmed=False),
            chapter_title="草稿干扰章节",
            chapter_summary="草稿阶段干扰数据，不应对学生检索可见。",
            chapter_confirmation="pending",
            uploaded_at=_BASE_TIMESTAMP + timedelta(hours=20),
        )

        # 3. 目标课程干扰视频 B：pending_review（80 条字幕，pending 与 confirmed 各半，含待审核专属词及 5 个命中词）
        _insert_video_with_segments(
            connection,
            video_key="target-pending-review-01",
            course_id=target_course_id,
            teacher_id=teacher.id,
            title="待审核回退干扰视频（不应被检索）",
            original_filename="m05-interference-pending-review.mp4",
            video_status="pending_review",
            task_progress="succeeded",
            segments=_build_interference_segments("待审核回退专属词", 80, mix_confirmed=True),
            chapter_title="待审核干扰章节",
            chapter_summary="待审核阶段干扰数据，不应对学生检索可见。",
            chapter_confirmation="pending",
            uploaded_at=_BASE_TIMESTAMP + timedelta(hours=21),
        )

        # 4. 跨课程干扰视频：课程 B 2 个已发布视频（共 200 条已确认字幕，含跨课专属词及 5 个命中词）
        for other_idx in (1, 2):
            raw_other = _build_interference_segments("跨课程隔离专属词", 100, mix_confirmed=False)
            other_segments = [(seq, text, start, end, "confirmed") for seq, text, start, end, _ in raw_other]
            _insert_video_with_segments(
                connection,
                video_key=f"other-pub-{other_idx:02d}",
                course_id=other_course_id,
                teacher_id=teacher.id,
                title=f"对照课程 B 第 {other_idx:02d} 讲（跨课干扰）",
                original_filename=f"m05-other-course-{other_idx:02d}.mp4",
                video_status="published",
                task_progress="succeeded",
                segments=other_segments,
                chapter_title=f"跨课对照章节 {other_idx:02d}",
                chapter_summary="用于验证学生检索目标课程时不会泄露其他课程的已发布字幕。",
                chapter_confirmation="confirmed",
                uploaded_at=_BASE_TIMESTAMP + timedelta(hours=22 + other_idx),
            )

    return export_manifest(engine)


def main() -> None:
    parser = argparse.ArgumentParser(description="在隔离数据库初始化 #33（NFR-SRC-01）压测数据集 M-05")
    parser.add_argument("--database-url", help="显式指定隔离数据库 URL")
    parser.add_argument("--allow-non-loopback", action="store_true", help="允许连接非回环隔离数据库主机（如 Compose 内 db）")
    parser.add_argument("--export-manifest-only", action="store_true", help="仅从已初始化的隔离库校验并导出 manifest.json")
    parser.add_argument("--manifest", type=Path, help="将预期真值清单写入指定 JSON 文件（不传则打印到 stdout）")
    arguments = parser.parse_args()

    try:
        url = _resolve_target_url(arguments.database_url)
        validate_isolated_target(url, allow_non_loopback=arguments.allow_non_loopback)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None

    engine = sa.create_engine(url, pool_pre_ping=True)
    try:
        if arguments.export_manifest_only:
            manifest = export_manifest(engine)
        else:
            password = resolve_test_password()
            manifest = seed_m05(engine, password=password)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except IntegrityError:
        raise SystemExit("数据库完整性约束冲突，请确认隔离库已全新迁移至最新 Alembic 单头。") from None
    except SQLAlchemyError as exc:
        raise SystemExit(f"数据库操作失败，请检查隔离库连接与迁移状态：{type(exc).__name__}") from None
    finally:
        engine.dispose()

    rendered = json.dumps(manifest, ensure_ascii=False, indent=2)
    if arguments.manifest is not None:
        arguments.manifest.parent.mkdir(parents=True, exist_ok=True)
        arguments.manifest.write_text(rendered + "\n", encoding="utf-8")
        print(f"M-05 清单已写入：{arguments.manifest}", file=sys.stderr)
    else:
        print(rendered)


if __name__ == "__main__":
    main()
