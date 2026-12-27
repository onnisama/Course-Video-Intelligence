"""在隔离环境初始化 v0.2（#110）四人交叉验收所需的合成数据与本地样片。

复用 ``app.seed_course_roles`` 口令读取与 ``tests.generation_sample`` 短样片生成，
并用 ``ffmpeg`` 在被忽略目录（默认 ``data/local/v02-acceptance-media``）生成
3600 秒真实时长低码率静音 MP4（M-03），不提交二进制样片，也不调用任何外部 AI API。

安全边界：
- 无条件拒绝连接端口 ``18081`` / ``28081``（共享联调环境与 SSH 隧道）。
- 非 SQLite 且非回环主机须显式传入 ``--allow-non-loopback``。
- M-03 为静音合成视频，仅用于审核、长列表、重审与发布回归，不替代真人有声长视频抽查。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import shutil
import subprocess
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app import auth, courses, models, permissions, seed_course_roles
from app.courses import CourseRole
from app.database import load_settings
from tests.generation_sample import make_sample

_BLOCKED_PORTS = frozenset({18081, 28081})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DEFAULT_MEDIA_DIR = Path(__file__).resolve().parents[2] / "data" / "local" / "v02-acceptance-media"
_DEFAULT_M03_SECONDS = 3600
_MIN_M03_SECONDS = 961
_M03_SUBTITLE_COUNT = 210
_REF_SEGMENT_SEQ = 13
_REF_SEGMENT_START = Decimal("118.0")
_REF_SEGMENT_END = Decimal("120.0")
_REF_CHAPTER_C2_SEQ = 2
_REF_CHAPTER_C2_START = Decimal("300.0")
_REF_CHAPTER_C2_END = Decimal("960.0")
_FULL_SERVICES = ["asr", "llm"]
_FULL_CATEGORIES = ["audio", "subtitle_text"]
_FULL_RECIPIENTS = {"asr": "bailian", "llm": "tongji"}
_PURPOSE = "subtitle_and_chapter_generation"

ACCOUNT_NAMES = (
    "teacher_a",
    "teacher_b",
    "ta_a",
    "student_a",
    "student_b",
    "no_create_user",
    "inactive_user",
)


@dataclass(frozen=True)
class SeededVideo:
    label: str
    course_id: UUID
    video_id: UUID
    status: str
    storage_key: str
    ref_segment_s: UUID | None = None
    ref_chapter_c2: UUID | None = None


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
        username=settings.get("POSTGRES_USER") or "course_video",
        password=password,
        host=settings.get("POSTGRES_HOST") or "127.0.0.1",
        port=port,
        database=settings.get("POSTGRES_DB") or "course_video",
    )


def validate_isolated_target(url: URL, *, allow_non_loopback: bool = False) -> None:
    """拦截共享环境端口与未显式确认的非回环数据库主机。"""
    if url.get_backend_name() == "sqlite":
        return
    if url.port in _BLOCKED_PORTS:
        raise ValueError(f"拒绝连接共享环境端口 {url.port}。")
    host = (url.host or "").lower()
    if host not in _LOOPBACK_HOSTS and not allow_non_loopback:
        raise ValueError(
            f"目标数据库主机 {url.host!r} 不是回环地址；若确为隔离环境请显式传入 --allow-non-loopback。"
        )


def make_silent_mp4(destination: Path, *, duration_seconds: int = _DEFAULT_M03_SECONDS, ffmpeg: str = "ffmpeg") -> None:
    """生成指定真实时长的低码率静音 H.264/AAC MP4，供长列表与跳转定位回归使用。"""
    if duration_seconds < _MIN_M03_SECONDS:
        raise ValueError(f"M-03 时长至少为 {_MIN_M03_SECONDS} 秒，以确保覆盖参考章节 C2（300–960s）。")
    destination.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            ffmpeg, "-v", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", f"color=c=0x1e293b:s=320x180:r=1:d={duration_seconds}",
            "-f", "lavfi", "-i", "anullsrc=channel_layout=mono:sample_rate=48000",
            "-t", str(duration_seconds),
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage",
            "-pix_fmt", "yuv420p", "-threads", "1",
            "-c:a", "aac", "-b:a", "16k",
            "-movflags", "+faststart",
            str(destination),
        ],
        timeout=300,
        check=True,
    )


def build_m03_segments(total_seconds: int = _DEFAULT_M03_SECONDS) -> list[tuple[int, str, Decimal, Decimal]]:
    """构造 210 条连续不重叠字幕，包含序号 13 的参考字幕 S（118.0–120.0s）。"""
    if total_seconds < _MIN_M03_SECONDS:
        raise ValueError(f"M-03 时长至少为 {_MIN_M03_SECONDS} 秒。")
    segments: list[tuple[int, str, Decimal, Decimal]] = []
    for seq in range(1, 12):
        start = Decimal((seq - 1) * 10)
        end = Decimal(seq * 10)
        segments.append((seq, f"合成字幕第 {seq:03d} 条（前段样例）。", start, end))
    segments.append((12, "合成字幕第 012 条（参考字幕 S 前一句）。", Decimal("110.0"), _REF_SEGMENT_START))
    segments.append((_REF_SEGMENT_SEQ, "参考字幕 S：用于验证定位、校对修订与重审隔离。", _REF_SEGMENT_START, _REF_SEGMENT_END))

    tail_count = _M03_SUBTITLE_COUNT - _REF_SEGMENT_SEQ
    span = Decimal(total_seconds) - _REF_SEGMENT_END
    prev_end = _REF_SEGMENT_END
    for offset in range(1, tail_count + 1):
        seq = _REF_SEGMENT_SEQ + offset
        end = (
            Decimal(total_seconds)
            if offset == tail_count
            else (_REF_SEGMENT_END + span * offset / tail_count).quantize(Decimal("0.001"))
        )
        segments.append((seq, f"合成字幕第 {seq:03d} 条（长列表分页样例）。", prev_end, end))
        prev_end = end
    return segments


def build_m03_chapters(total_seconds: int = _DEFAULT_M03_SECONDS) -> list[tuple[int, str, str, Decimal, Decimal]]:
    """构造 3 个候选章节，包含序号 2 的参考章节 C2（300.0–960.0s）。"""
    if total_seconds < _MIN_M03_SECONDS:
        raise ValueError(f"M-03 时长至少为 {_MIN_M03_SECONDS} 秒。")
    return [
        (1, "第一章：课程导入与基础概念", "涵盖前 5 分钟的合成导入内容，用于验证分页与章节列表展示。", Decimal("0.0"), _REF_CHAPTER_C2_START),
        (
            _REF_CHAPTER_C2_SEQ,
            "第二章：参考章节 C2（边界与重审验证）",
            "初始区间 300.0–960.0 秒，用于 B-01、D-01、D-03 与 X-05 修订及重审隔离验收。",
            _REF_CHAPTER_C2_START,
            _REF_CHAPTER_C2_END,
        ),
        (3, "第三章：总结与综合复习", "覆盖 960 秒至视频末尾的合成收尾内容。", _REF_CHAPTER_C2_END, Decimal(total_seconds)),
    ]


def _iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _insert_authorization(
    connection: sa.Connection,
    *,
    video_id: UUID,
    actor_id: UUID,
    now: datetime,
    recipients: dict[str, str] | None,
) -> UUID:
    auth_id = uuid4()
    connection.execute(
        models.external_processing_authorizations.insert().values(
            authorization_id=auth_id,
            video_id=video_id,
            confirmed_by=actor_id,
            confirmed_at=now - timedelta(hours=1),
            services=_FULL_SERVICES,
            data_categories=_FULL_CATEGORIES,
            recipients=sa.null() if recipients is None else recipients,
            purpose=_PURPOSE,
            valid_until=now + timedelta(days=7),
        )
    )
    return auth_id


def _insert_video_file(media_dir: Path, source: Path, course_id: UUID, video_id: UUID, *, overwrite: bool) -> tuple[str, int, Path]:
    storage_key = f"{course_id}/{video_id}.mp4"
    target = media_dir / storage_key
    if target.exists() and not overwrite:
        raise FileExistsError(f"媒体文件已存在：{target}（如需覆盖请传入 --overwrite-media）。")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return storage_key, target.stat().st_size, target


def _insert_video_bundle(
    connection: sa.Connection,
    *,
    label: str,
    course_id: UUID,
    uploader_id: UUID,
    reviewer_id: UUID | None,
    title: str,
    original_filename: str,
    source: Path,
    media_dir: Path,
    created_files: list[Path],
    overwrite_media: bool,
    now: datetime,
    video_status: str,
    duration_seconds: Decimal | None,
    auth_mode: str,
    task_progress: str | None,
    segments: list[tuple[int, str, Decimal, Decimal]] = (),
    chapter_rows: list[tuple[int, str, str, Decimal, Decimal]] = (),
    failure_reason: str | None = None,
) -> SeededVideo:
    video_id = uuid4()
    storage_key, size_bytes, target = _insert_video_file(
        media_dir, source, course_id, video_id, overwrite=overwrite_media,
    )
    created_files.append(target)

    published_at = now if video_status == "published" else None
    content_version = 1 if video_status == "published" else 0
    connection.execute(
        models.videos.insert().values(
            video_id=video_id,
            course_id=course_id,
            uploaded_by=uploader_id,
            title=title,
            original_filename=original_filename,
            uploaded_at=now,
            video_status=video_status,
            size_bytes=size_bytes,
            media_type="video/mp4",
            storage_key=storage_key,
            duration_seconds=duration_seconds,
            published_at=published_at,
            content_version=content_version,
        )
    )

    auth_id: UUID | None = None
    if auth_mode == "full":
        auth_id = _insert_authorization(
            connection, video_id=video_id, actor_id=uploader_id, now=now, recipients=_FULL_RECIPIENTS,
        )
    elif auth_mode == "legacy_null_recipients":
        auth_id = _insert_authorization(
            connection, video_id=video_id, actor_id=uploader_id, now=now, recipients=None,
        )

    task_id: UUID | None = None
    if task_progress is not None:
        if auth_id is None:
            raise ValueError(f"视频 {label} 创建生成任务前必须具备授权。")
        task_id = uuid4()
        connection.execute(
            models.generation_tasks.insert().values(
                task_id=task_id,
                video_id=video_id,
                attempt_no=1,
                progress=task_progress,
                failure_reason=failure_reason if task_progress == "failed" else None,
                authorization_id=auth_id,
                started_at=now - timedelta(minutes=10),
                finished_at=now - timedelta(minutes=5),
            )
        )

    confirmation = "confirmed" if video_status == "published" else "pending"
    ref_segment_s: UUID | None = None
    if segments:
        assert task_id is not None
        payload = []
        for seq, text, start, end in segments:
            seg_id = uuid4()
            if seq == _REF_SEGMENT_SEQ:
                ref_segment_s = seg_id
            payload.append({
                "segment_id": seg_id,
                "video_id": video_id,
                "generation_task_id": task_id,
                "sequence_no": seq,
                "text": text,
                "start_seconds": start,
                "end_seconds": end,
                "confirmation": confirmation,
                "version": 1,
                "updated_at": now,
            })
        connection.execute(models.subtitle_segments.insert(), payload)

    ref_chapter_c2: UUID | None = None
    if chapter_rows:
        assert task_id is not None
        payload = []
        for seq, ch_title, summary, start, end in chapter_rows:
            ch_id = uuid4()
            if seq == _REF_CHAPTER_C2_SEQ:
                ref_chapter_c2 = ch_id
            payload.append({
                "chapter_id": ch_id,
                "video_id": video_id,
                "generation_task_id": task_id,
                "sequence_no": seq,
                "title": ch_title,
                "summary": summary,
                "start_seconds": start,
                "end_seconds": end,
                "confirmation": confirmation,
                "version": 1,
                "updated_at": now,
            })
        connection.execute(models.chapters.insert(), payload)

    if video_status == "published":
        submitter = reviewer_id or uploader_id
        connection.execute(
            models.review_submissions.insert().values(
                submission_id=uuid4(),
                video_id=video_id,
                submitted_by=submitter,
                submitted_at=now - timedelta(minutes=1),
            )
        )
        connection.execute(
            models.revision_logs.insert().values(
                revision_id=uuid4(),
                video_id=video_id,
                action="publish",
                operator_id=uploader_id,
                old_value={"video_status": "pending_review", "published_at": None},
                new_value={"video_status": "published", "published_at": _iso_utc(now)},
                operated_at=now,
            )
        )

    return SeededVideo(
        label=label,
        course_id=course_id,
        video_id=video_id,
        status=video_status,
        storage_key=storage_key,
        ref_segment_s=ref_segment_s,
        ref_chapter_c2=ref_chapter_c2,
    )


def _prepare_sample_files(media_dir: Path, *, m03_seconds: int, overwrite: bool, ffmpeg: str) -> dict[str, Path]:
    samples_dir = media_dir / "samples"
    m01_no_audio = samples_dir / "m01_no_audio.mp4"
    m02_sample = samples_dir / "m02_sample.mp4"
    m03_sample = samples_dir / f"m03_silent_{m03_seconds}s.mp4"

    if overwrite or not m01_no_audio.exists():
        make_sample(m01_no_audio, audio_delay=None)
    if overwrite or not m02_sample.exists():
        make_sample(m02_sample, audio_delay=0)
    if overwrite or not m03_sample.exists():
        make_silent_mp4(m03_sample, duration_seconds=m03_seconds, ffmpeg=ffmpeg)

    return {"m01_no_audio": m01_no_audio, "m02": m02_sample, "m03": m03_sample}


def seed_v02(
    engine: Engine,
    *,
    password: str,
    media_dir: Path,
    m03_seconds: int = _DEFAULT_M03_SECONDS,
    overwrite_media: bool = False,
    ffmpeg: str = "ffmpeg",
) -> dict[str, object]:
    """生成合成样片并在单个事务内写入 v0.2 验收初态。"""
    if not 1 <= len(password) <= auth.PASSWORD_MAX_LENGTH:
        raise ValueError(f"测试密码长度应在 1 到 {auth.PASSWORD_MAX_LENGTH} 个字符之间。")
    if m03_seconds < _MIN_M03_SECONDS:
        raise ValueError(f"M-03 时长至少为 {_MIN_M03_SECONDS} 秒。")

    media_dir = media_dir.resolve()
    samples = _prepare_sample_files(media_dir, m03_seconds=m03_seconds, overwrite=overwrite_media, ffmpeg=ffmpeg)
    m02_segments = [
        (1, "今天介绍软件测试的目的。", Decimal("0.0"), Decimal("5.0")),
        (2, "我们用一个例子说明边界值测试。", Decimal("5.0"), Decimal("12.0")),
    ]
    m02_chapters = [
        (1, "软件测试与边界值", "介绍软件测试的目的，并引出边界值测试。", Decimal("0.0"), Decimal("12.0")),
    ]
    m03_segments = build_m03_segments(m03_seconds)
    m03_chapters = build_m03_chapters(m03_seconds)
    created_files: list[Path] = []
    now = datetime.now(UTC)

    try:
        with engine.begin() as connection:
            existing = connection.execute(
                sa.select(models.users.c.username).where(models.users.c.username.in_(ACCOUNT_NAMES))
            ).scalars().all()
            if existing:
                raise ValueError(f"测试账号已存在：{'、'.join(sorted(existing))}。")

            users = {name: auth._create_account(connection, name, password) for name in ACCOUNT_NAMES}
            connection.execute(
                models.users.update().where(models.users.c.id == users["inactive_user"].id).values(is_active=False)
            )
            permissions._grant_creation(connection, users["teacher_a"].id)
            permissions._grant_creation(connection, users["teacher_b"].id)

            course_a = courses._create_course(connection, users["teacher_a"].id, "v0.2 验收课程 A（合成）").id
            courses._grant_course_role(connection, course_a, users["ta_a"].id, CourseRole.TA, users["teacher_a"].id)
            courses._grant_course_role(
                connection, course_a, users["student_a"].id, CourseRole.STUDENT, users["teacher_a"].id,
            )

            course_b = courses._create_course(connection, users["teacher_b"].id, "v0.2 验收课程 B（合成）").id
            courses._grant_course_role(
                connection, course_b, users["student_b"].id, CourseRole.STUDENT, users["teacher_b"].id,
            )

            seeded_videos = [
                _insert_video_bundle(
                    connection, label="m02_draft", course_id=course_a, uploader_id=users["teacher_a"].id,
                    reviewer_id=None, title="M-02 待授权首次生成（12s）", original_filename="m02-draft.mp4",
                    source=samples["m02"], media_dir=media_dir, created_files=created_files,
                    overwrite_media=overwrite_media, now=now - timedelta(minutes=6),
                    video_status="draft", duration_seconds=None, auth_mode="none", task_progress=None,
                ),
                _insert_video_bundle(
                    connection, label="m02_legacy_auth", course_id=course_a, uploader_id=users["teacher_a"].id,
                    reviewer_id=None, title="M-02 历史空平台授权（需重确认）", original_filename="m02-legacy-auth.mp4",
                    source=samples["m02"], media_dir=media_dir, created_files=created_files,
                    overwrite_media=overwrite_media, now=now - timedelta(minutes=5),
                    video_status="draft", duration_seconds=None, auth_mode="legacy_null_recipients", task_progress=None,
                ),
                _insert_video_bundle(
                    connection, label="m02_failed", course_id=course_a, uploader_id=users["teacher_a"].id,
                    reviewer_id=None, title="M-02 生成失败待重试（12s）", original_filename="m02-failed.mp4",
                    source=samples["m02"], media_dir=media_dir, created_files=created_files,
                    overwrite_media=overwrite_media, now=now - timedelta(minutes=4),
                    video_status="draft", duration_seconds=None, auth_mode="full", task_progress="failed",
                    failure_reason="语音识别超时，请稍后重试",
                ),
                _insert_video_bundle(
                    connection, label="m02_pending_review", course_id=course_a, uploader_id=users["teacher_a"].id,
                    reviewer_id=users["ta_a"].id, title="M-02 待审核未确认（2字幕1章）", original_filename="m02-pending.mp4",
                    source=samples["m02"], media_dir=media_dir, created_files=created_files,
                    overwrite_media=overwrite_media, now=now - timedelta(minutes=3),
                    video_status="pending_review", duration_seconds=Decimal("12"), auth_mode="full",
                    task_progress="succeeded", segments=m02_segments, chapter_rows=m02_chapters,
                ),
                _insert_video_bundle(
                    connection, label="m02_published", course_id=course_a, uploader_id=users["teacher_a"].id,
                    reviewer_id=users["ta_a"].id, title="M-02 已发布对照播放（12s）", original_filename="m02-published.mp4",
                    source=samples["m02"], media_dir=media_dir, created_files=created_files,
                    overwrite_media=overwrite_media, now=now - timedelta(minutes=2),
                    video_status="published", duration_seconds=Decimal("12"), auth_mode="full",
                    task_progress="succeeded", segments=m02_segments, chapter_rows=m02_chapters,
                ),
                _insert_video_bundle(
                    connection, label="m03_review", course_id=course_a, uploader_id=users["teacher_a"].id,
                    reviewer_id=users["ta_a"].id, title=f"M-03 长列表待审核（{m03_seconds}s 静音）",
                    original_filename="m03-review.mp4", source=samples["m03"], media_dir=media_dir,
                    created_files=created_files, overwrite_media=overwrite_media, now=now - timedelta(minutes=1),
                    video_status="pending_review", duration_seconds=Decimal(m03_seconds), auth_mode="full",
                    task_progress="succeeded", segments=m03_segments, chapter_rows=m03_chapters,
                ),
                _insert_video_bundle(
                    connection, label="m03_published", course_id=course_a, uploader_id=users["teacher_a"].id,
                    reviewer_id=users["ta_a"].id, title=f"M-03 已发布重审隔离（{m03_seconds}s 静音）",
                    original_filename="m03-published.mp4", source=samples["m03"], media_dir=media_dir,
                    created_files=created_files, overwrite_media=overwrite_media, now=now,
                    video_status="published", duration_seconds=Decimal(m03_seconds), auth_mode="full",
                    task_progress="succeeded", segments=m03_segments, chapter_rows=m03_chapters,
                ),
                _insert_video_bundle(
                    connection, label="m02_other_published", course_id=course_b, uploader_id=users["teacher_b"].id,
                    reviewer_id=None, title="课程 B 已发布视频（跨课隔离）", original_filename="course-b-published.mp4",
                    source=samples["m02"], media_dir=media_dir, created_files=created_files,
                    overwrite_media=overwrite_media, now=now,
                    video_status="published", duration_seconds=Decimal("12"), auth_mode="full",
                    task_progress="succeeded", segments=m02_segments, chapter_rows=m02_chapters,
                ),
            ]
    except Exception:
        for path in created_files:
            path.unlink(missing_ok=True)
        raise

    return {
        "media_dir": str(media_dir),
        "samples": {key: str(value) for key, value in samples.items()},
        "courses": {"course_a": str(course_a), "course_b": str(course_b)},
        "accounts": {name: str(identity.id) for name, identity in users.items()},
        "m03_seconds": m03_seconds,
        "m03_subtitle_count": len(m03_segments),
        "m03_chapter_count": len(m03_chapters),
        "videos": {
            item.label: {
                "course_id": str(item.course_id),
                "video_id": str(item.video_id),
                "status": item.status,
                "storage_key": item.storage_key,
                **({"ref_segment_s": str(item.ref_segment_s)} if item.ref_segment_s else {}),
                **({"ref_chapter_c2": str(item.ref_chapter_c2)} if item.ref_chapter_c2 else {}),
            }
            for item in seeded_videos
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="在隔离环境初始化 v0.2（#110）合成验收数据与样片")
    parser.add_argument("--database-url", help="显式指定隔离数据库 URL（如临时 PostgreSQL 或 SQLite）")
    parser.add_argument("--media-dir", type=Path, default=_DEFAULT_MEDIA_DIR, help="本地合成样片输出目录（勿提交入库）")
    parser.add_argument("--m03-seconds", type=int, default=_DEFAULT_M03_SECONDS, help="M-03 静音 MP4 时长（秒，默认 3600）")
    parser.add_argument("--overwrite-media", action="store_true", help="覆盖已存在的同名样片文件")
    parser.add_argument("--allow-non-loopback", action="store_true", help="允许连接非回环隔离数据库主机（如独立 Compose 内 db）")
    parser.add_argument("--manifest", type=Path, help="将初始化结果摘要（不含密码）写入指定 JSON 文件")
    arguments = parser.parse_args()

    try:
        url = _resolve_target_url(arguments.database_url)
        validate_isolated_target(url, allow_non_loopback=arguments.allow_non_loopback)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None

    password = seed_course_roles.resolve_password()
    ffmpeg = load_settings().get("FFMPEG_PATH") or "ffmpeg"
    engine = sa.create_engine(url, pool_pre_ping=True)
    try:
        manifest = seed_v02(
            engine,
            password=password,
            media_dir=arguments.media_dir,
            m03_seconds=arguments.m03_seconds,
            overwrite_media=arguments.overwrite_media,
            ffmpeg=ffmpeg,
        )
    except (ValueError, FileExistsError) as exc:
        raise SystemExit(str(exc)) from None
    except IntegrityError:
        raise SystemExit("数据库完整性约束冲突（唯一键或 CHECK 约束），请检查迁移版本与隔离库状态。") from None
    except SQLAlchemyError:
        raise SystemExit("无法写入测试数据，请检查数据库连接与 Alembic 0010 迁移。") from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"样片生成失败：{exc}") from None
    finally:
        engine.dispose()

    rendered = json.dumps(manifest, ensure_ascii=False, indent=2)
    if arguments.manifest is not None:
        arguments.manifest.parent.mkdir(parents=True, exist_ok=True)
        arguments.manifest.write_text(rendered + "\n", encoding="utf-8")
        print(f"清单已写入：{arguments.manifest}")
    print(rendered)


if __name__ == "__main__":
    main()
