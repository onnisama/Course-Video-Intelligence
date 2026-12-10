"""课程视频文件的校验与保存。调用方须先校验课程和上传权限。

通过 VIDEO_STORAGE_DIR 指定本地存储根目录。VIDEO_MAX_UPLOAD_BYTES 可覆盖
开发阶段暂用的 1 GiB 单文件上限。FFPROBE_PATH 可指定 ffprobe 可执行文件。
"""

from dataclasses import dataclass
import json
import logging
from pathlib import Path, PureWindowsPath
import subprocess
from tempfile import NamedTemporaryFile
from typing import BinaryIO
from uuid import UUID, uuid4

from app.database import load_settings

_CANDIDATE_MAX_UPLOAD_BYTES = 1024**3
_CANDIDATE_FORMAT = "MP4（H.264 视频、AAC 音频）"
_MP4_BRANDS = {
    "mp41", "mp42", "avc1", "isom", "iso2", "iso3", "iso4", "iso5", "iso6",
    "iso7", "iso8", "iso9", "isoa", "isob", "isoc", "M4V ", "MSNV",
}
_COPY_CHUNK_BYTES = 1024**2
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


def _unsupported_format() -> VideoUploadError:
    return VideoUploadError(415, "UNSUPPORTED_VIDEO_FORMAT", supported_formats=[_CANDIDATE_FORMAT])


def _upload_settings() -> tuple[Path, int, str]:
    settings = load_settings()
    storage_dir = settings.get("VIDEO_STORAGE_DIR")
    raw_limit = settings.get("VIDEO_MAX_UPLOAD_BYTES")
    try:
        max_bytes = int(raw_limit) if raw_limit is not None else _CANDIDATE_MAX_UPLOAD_BYTES
        if not storage_dir or max_bytes < 1:
            raise ValueError("需要配置视频存储目录和正整数的单文件上限。")
    except ValueError as exc:
        raise VideoUploadError(503, "VIDEO_SERVICE_UNAVAILABLE") from exc
    return Path(storage_dir), max_bytes, settings.get("FFPROBE_PATH") or "ffprobe"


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


def _validate_mp4(path: Path, ffprobe: str) -> None:
    # ffprobe 的 MOV 解封装器同时支持 MP4 等容器，需再核对容器标识和音视频编码。
    probe = subprocess.run(
        [
            ffprobe, "-v", "error", "-f", "mov",
            "-enable_drefs", "0", "-use_absolute_path", "0", "-protocol_whitelist", "file",
            "-show_entries", "format_tags=major_brand:stream=codec_type,codec_name:stream_disposition=attached_pic",
            "-of", "json", "-i", str(path),
        ],
        capture_output=True, encoding="utf-8", timeout=20, check=False,
    )
    if probe.returncode != 0:
        raise _unsupported_format()
    try:
        metadata = json.loads(probe.stdout)
    except json.JSONDecodeError as exc:
        raise VideoUploadError(503, "VIDEO_SERVICE_UNAVAILABLE") from exc

    major_brand = metadata.get("format", {}).get("tags", {}).get("major_brand")
    streams = metadata.get("streams", [])
    video_codecs = {
        stream.get("codec_name") for stream in streams
        if stream.get("codec_type") == "video" and not stream.get("disposition", {}).get("attached_pic")
    }
    audio_codecs = {stream.get("codec_name") for stream in streams if stream.get("codec_type") == "audio"}
    if major_brand not in _MP4_BRANDS or video_codecs != {"h264"} or audio_codecs != {"aac"}:
        raise _unsupported_format()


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

    storage_dir, max_bytes, ffprobe = _upload_settings()
    staging_path = None
    try:
        storage_dir = storage_dir.resolve()
        storage_dir.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=storage_dir, prefix=".upload-", suffix=".part", delete=False) as staging_file:
            staging_path = Path(staging_file.name)
            size_bytes = _copy_with_size_limit(source, staging_file, max_bytes)

        _validate_mp4(staging_path, ffprobe)

        video_id = uuid4()
        storage_key = f"{course_id}/{video_id}.mp4"
        target = storage_dir / storage_key
        target.parent.mkdir(exist_ok=True)
        stored_file = StoredVideoFile(video_id, storage_key, original_filename, size_bytes, "video/mp4")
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
