"""课程视频文件的校验与保存。调用方须先校验课程和上传权限。

通过 VIDEO_STORAGE_DIR 指定本地存储根目录。VIDEO_MAX_UPLOAD_BYTES 可覆盖
开发阶段暂用的 1 GiB 单文件上限。FFPROBE_PATH 和 FFMPEG_PATH 可指定媒体工具路径。
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
import logging
from pathlib import Path, PureWindowsPath
import re
import subprocess
from tempfile import NamedTemporaryFile, TemporaryFile
from threading import BoundedSemaphore
from typing import BinaryIO
from uuid import UUID, uuid4

from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app import models, videos
from app.database import load_settings

_CANDIDATE_MAX_UPLOAD_BYTES = 1024**3
_CANDIDATE_FORMAT = "MP4（H.264 视频、AAC 音频）"
_MP4_BRANDS = {
    "mp41", "mp42", "avc1", "isom", "iso2", "iso3", "iso4", "iso5", "iso6",
    "iso7", "iso8", "iso9", "isoa", "isob", "isoc", "M4V ", "MSNV",
}
_COPY_CHUNK_BYTES = 1024**2
_DECODE_TIMEOUT_SECONDS = 300
_MEDIA_CHECK_SLOTS = BoundedSemaphore(2)
_MOV_INPUT = ("-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0", "-protocol_whitelist", "file")
_PROBE_LOG_LEVEL = re.compile(r"\[(warning|error|fatal|panic)\]")
_MEDIA_RESOURCE_ERROR = re.compile(
    r"\b(?:cannot allocate memory|out of memory|memory allocation failed|resource temporarily unavailable)\b",
    re.IGNORECASE,
)
_LOGGER = logging.getLogger(__name__)


class VideoUploadError(Exception):
    """供上传接口映射的文件校验或存储错误。"""

    def __init__(self, status_code: int, code: str, **details: int | list[str]) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.detail = {"code": code, **details}


@dataclass(frozen=True)
class StoredVideoFile:
    video_id: UUID
    storage_key: str
    original_filename: str
    size_bytes: int
    media_type: str
    storage_path: Path = field(repr=False)


def _unsupported_format() -> VideoUploadError:
    return VideoUploadError(415, "UNSUPPORTED_VIDEO_FORMAT", supported_formats=[_CANDIDATE_FORMAT])


def _upload_settings() -> tuple[Path, int, str, str]:
    settings = load_settings()
    storage_dir = settings.get("VIDEO_STORAGE_DIR")
    raw_limit = settings.get("VIDEO_MAX_UPLOAD_BYTES")
    try:
        max_bytes = int(raw_limit) if raw_limit is not None else _CANDIDATE_MAX_UPLOAD_BYTES
        if not storage_dir or max_bytes < 1:
            raise ValueError("需要配置视频存储目录和正整数的单文件上限。")
    except ValueError as exc:
        raise VideoUploadError(503, "VIDEO_SERVICE_UNAVAILABLE") from exc
    ffprobe = settings.get("FFPROBE_PATH") or "ffprobe"
    ffmpeg = settings.get("FFMPEG_PATH") or "ffmpeg"
    return Path(storage_dir), max_bytes, ffprobe, ffmpeg


def _copy_with_size_limit(source: BinaryIO, destination: BinaryIO, max_bytes: int) -> int:
    size_bytes = 0
    while chunk := source.read(min(_COPY_CHUNK_BYTES, max_bytes - size_bytes + 1)):
        size_bytes += len(chunk)
        if size_bytes > max_bytes:
            raise VideoUploadError(413, "VIDEO_TOO_LARGE", max_size_bytes=max_bytes)
        destination.write(chunk)

    if size_bytes == 0:
        raise VideoUploadError(422, "INVALID_REQUEST")
    return size_bytes


def _read_mp4_report(report: Iterable[str]) -> tuple[str | None, list[dict[str, str]]]:
    major_brand = None
    streams = []
    for line in report:
        section, _, fields = line.rstrip("\r\n").partition("|")
        if section == "packet":
            # FFprobe 的 compact 格式把本次选中的 flags 字段放在包的附加数据之前。
            flags_field = fields.split("|", 1)[0]
            if not flags_field.startswith("flags="):
                raise VideoUploadError(503, "VIDEO_SERVICE_UNAVAILABLE")
            if "C" in flags_field.removeprefix("flags="):
                raise _unsupported_format()
        elif section in {"stream", "format"}:
            values = dict(field.split("=", 1) for field in fields.split("|") if "=" in field)
            if section == "stream":
                streams.append(values)
            else:
                major_brand = values.get("tag:major_brand")
    return major_brand, streams


def _check_media_diagnostics(returncode: int, lines: Iterable[str], *, allow_probe_warnings: bool = False) -> None:
    # 进程被信号终止，或明确报告资源不足时，提示稍后重试。
    if returncode < 0:
        raise VideoUploadError(503, "VIDEO_SERVICE_UNAVAILABLE")

    # 工具可能先打印解码错误，后说明资源不足，逐行检查后再判定文件损坏。
    invalid_media = returncode != 0
    for line in lines:
        if _MEDIA_RESOURCE_ERROR.search(line):
            raise VideoUploadError(503, "VIDEO_SERVICE_UNAVAILABLE")
        if allow_probe_warnings:
            if not line.strip():
                continue
            # FFprobe 5.1 对残缺末包可能只输出 Packet corrupt 警告。
            level = _PROBE_LOG_LEVEL.search(line)
            if level and level.group(1) == "warning" and "packet corrupt" not in line.lower():
                continue
        invalid_media = True
    if invalid_media:
        raise _unsupported_format()


def _check_mp4_packets(path: Path, ffprobe: str) -> None:
    # 同一次扫描的包报告和诊断分开写入临时文件，避免大量逐包输出占用内存。
    with (
        TemporaryFile(mode="w+t", encoding="utf-8") as report,
        TemporaryFile(mode="w+t", encoding="utf-8", errors="replace") as diagnostics,
    ):
        probe = subprocess.run(
            [
                ffprobe, "-v", "repeat+level+warning", *_MOV_INPUT,
                "-count_packets", "-show_packets", "-show_entries",
                "packet=flags:format_tags=major_brand:"
                "stream=codec_type,codec_name,nb_read_packets,nb_frames:stream_disposition=attached_pic",
                "-of", "compact", "-i", str(path),
            ],
            stdout=report, stderr=diagnostics, timeout=60, check=False,
        )
        diagnostics.seek(0)
        _check_media_diagnostics(probe.returncode, diagnostics, allow_probe_warnings=True)
        report.seek(0)
        major_brand, streams = _read_mp4_report(report)
    video_streams = [
        stream for stream in streams
        if stream.get("codec_type") == "video" and stream.get("disposition:attached_pic") != "1"
    ]
    audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
    if (
        major_brand not in _MP4_BRANDS
        or {stream.get("codec_name") for stream in video_streams} != {"h264"}
        or {stream.get("codec_name") for stream in audio_streams} != {"aac"}
    ):
        raise _unsupported_format()

    # 普通 MP4 可用样本表核对包数。分片 MP4 可能没有声明总数，仍须读到实际音视频包。
    for stream in video_streams + audio_streams:
        readable = str(stream.get("nb_read_packets", ""))
        expected = str(stream.get("nb_frames", ""))
        if not readable.isdecimal() or int(readable) == 0 or (expected.isdecimal() and int(readable) < int(expected)):
            raise _unsupported_format()


def _check_mp4_payload(path: Path, ffmpeg: str) -> None:
    # 包数和标记正常时，载荷仍可能无法解码。检查所有音视频轨道，排除封面，丢弃解码结果。
    with TemporaryFile() as errors:
        decoded = subprocess.run(
            [
                ffmpeg, "-nostdin", "-v", "error", "-xerror", "-abort_on", "empty_output_stream",
                "-filter_threads", "1", *_MOV_INPUT, "-threads", "2", "-err_detect", "explode",
                "-i", str(path), "-map", "0:V", "-map", "0:a", "-f", "null", "-",
            ],
            stdout=subprocess.DEVNULL, stderr=errors, timeout=_DECODE_TIMEOUT_SECONDS, check=False,
        )
        # 有些 H.264 解码错误只写入错误流，进程仍以 0 退出。
        errors.seek(0)
        _check_media_diagnostics(decoded.returncode, (line.decode("utf-8", errors="replace") for line in errors))


def _validate_mp4(path: Path, ffprobe: str, ffmpeg: str) -> None:
    # 限制每个后端进程同时运行的媒体检查数，避免并发大文件耗尽工作线程。
    if not _MEDIA_CHECK_SLOTS.acquire(blocking=False):
        raise VideoUploadError(503, "VIDEO_SERVICE_UNAVAILABLE")
    try:
        _check_mp4_packets(path, ffprobe)
        _check_mp4_payload(path, ffmpeg)
    finally:
        _MEDIA_CHECK_SLOTS.release()


def save_video_upload(course_id: UUID, original_filename: str, source: BinaryIO) -> StoredVideoFile:
    """从文件流当前位置读取，返回已保存的原视频及入库所需的文件信息。"""
    if (
        not original_filename.strip()
        or "\x00" in original_filename
        or PureWindowsPath(original_filename).name != original_filename
        or original_filename in {".", ".."}
    ):
        raise VideoUploadError(422, "INVALID_REQUEST")
    if Path(original_filename).suffix.lower() != ".mp4":
        raise _unsupported_format()

    storage_dir, max_bytes, ffprobe, ffmpeg = _upload_settings()
    staging_path = None
    try:
        storage_dir = storage_dir.resolve()
        storage_dir.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=storage_dir, prefix=".upload-", suffix=".part", delete=False) as staging_file:
            staging_path = Path(staging_file.name)
            size_bytes = _copy_with_size_limit(source, staging_file, max_bytes)

        _validate_mp4(staging_path, ffprobe, ffmpeg)

        video_id = uuid4()
        storage_key = f"{course_id}/{video_id}.mp4"
        target = storage_dir / storage_key
        target.parent.mkdir(exist_ok=True)
        stored_file = StoredVideoFile(
            video_id, storage_key, original_filename, size_bytes, "video/mp4", target,
        )
        staging_path.replace(target)
        staging_path = None
        return stored_file
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        raise VideoUploadError(503, "VIDEO_SERVICE_UNAVAILABLE") from exc
    finally:
        if staging_path is not None:
            try:
                staging_path.unlink(missing_ok=True)
            except OSError:
                _LOGGER.error("视频上传临时文件清理失败：%s", staging_path.name)


def save_course_video(
    engine: Engine,
    course_id: UUID,
    uploaded_by: UUID,
    *,
    original_filename: str,
    source: BinaryIO,
    title: str,
    idempotency_key: str | None = None,
) -> dict[str, str | UUID | datetime]:
    """保存已授权的课程视频，或返回同一次上传的已有回执。"""
    if "\x00" in title or (idempotency_key is not None and "\x00" in idempotency_key):
        raise VideoUploadError(422, "INVALID_REQUEST")
    existing = videos.find_upload_receipt(engine, course_id, uploaded_by, idempotency_key)
    if existing is not None:
        return existing

    saved = save_video_upload(course_id, original_filename, source)
    record = {
        "video_id": saved.video_id,
        "course_id": course_id,
        "title": title.strip() or saved.original_filename,
        "original_filename": saved.original_filename,
        "uploaded_at": datetime.now(UTC),
        "video_status": "draft",
    }
    inserted = False
    try:
        with engine.begin() as connection:
            connection.execute(
                models.videos.insert().values(
                    **record, uploaded_by=uploaded_by, size_bytes=saved.size_bytes,
                    media_type=saved.media_type, storage_key=saved.storage_key, idempotency_key=idempotency_key,
                )
            )
            inserted = True
    except SQLAlchemyError as exc:
        # 如果 INSERT 未完成，事务未提交。连接在 COMMIT 期间断开时，提交结果可能未知。
        if not inserted or isinstance(exc, IntegrityError):
            try:
                saved.storage_path.unlink(missing_ok=True)
            except OSError:
                _LOGGER.error("视频入库失败后的文件清理失败：%s", saved.video_id)
        else:
            _LOGGER.error("视频入库提交结果未知，保留文件待核对：%s", saved.video_id)
        if isinstance(exc, IntegrityError):
            # 同一个键的另一请求可能已提交，只清理本次候选文件并读取其回执。
            existing = videos.find_upload_receipt(engine, course_id, uploaded_by, idempotency_key)
            if existing is not None:
                return existing
        raise VideoUploadError(503, "VIDEO_SERVICE_UNAVAILABLE") from exc
    return record
