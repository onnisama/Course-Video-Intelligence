"""打开受控存储中的视频文件并按字节范围构造媒体响应。"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from os import fstat
from pathlib import Path
import re
from typing import BinaryIO

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from app.auth_routes import NO_STORE
from app.database import load_settings

_SINGLE_BYTE_RANGE = re.compile(r"bytes=([0-9]*)-([0-9]*)", re.IGNORECASE)
_CHUNK_BYTES = 64 * 1024


class VideoMediaUnavailable(Exception):
    """授权后无法从配置的存储读取此视频。"""


class VideoMediaMissing(VideoMediaUnavailable):
    """存储可用，但指定的原视频不存在或不是可用文件。"""


@dataclass(frozen=True)
class VideoMedia:
    file: BinaryIO
    size_bytes: int


@contextmanager
def open_media(storage_key: str) -> Iterator[VideoMedia]:
    """打开媒体并在播放响应结束后关闭文件。"""
    storage_dir = load_settings().get("VIDEO_STORAGE_DIR")
    if not storage_dir:
        raise VideoMediaUnavailable()
    try:
        root = Path(storage_dir).resolve(strict=True)
        if not root.is_dir():
            raise VideoMediaUnavailable()
    except (OSError, RuntimeError, ValueError) as exc:
        raise VideoMediaUnavailable() from exc
    try:
        path = (root / storage_key).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise VideoMediaMissing()
        video_file = path.open("rb")
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise VideoMediaMissing() from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise VideoMediaUnavailable() from exc

    with video_file:
        try:
            size_bytes = fstat(video_file.fileno()).st_size
        except OSError as exc:
            raise VideoMediaUnavailable() from exc
        if size_bytes < 1:
            raise VideoMediaMissing()
        yield VideoMedia(video_file, size_bytes)


def _requested_range(value: str, size_bytes: int) -> tuple[int, int] | None:
    """返回半开字节区间。忽略无效、未知单位及多段 Range。"""
    match = _SINGLE_BYTE_RANGE.fullmatch(value.strip())
    if match is None:
        return None
    first, last = match.groups()
    if not (first or last):
        return None
    try:
        if first:
            start = int(first)
            end = int(last) if last else size_bytes - 1
            if last and end < start:
                return None
        else:
            start = max(0, size_bytes - int(last))
            end = size_bytes - 1
    except ValueError:
        return None

    if start >= size_bytes:
        raise HTTPException(
            416,
            detail={"code": "RANGE_NOT_SATISFIABLE"},
            headers={**NO_STORE, "Content-Range": f"bytes */{size_bytes}"},
        )
    return start, min(end + 1, size_bytes)


def _read_bytes(video_file: BinaryIO, offset: int, length: int) -> Iterator[bytes]:
    video_file.seek(offset)
    while length:
        chunk = video_file.read(min(length, _CHUNK_BYTES))
        if not chunk:
            return
        yield chunk
        length -= len(chunk)


def stream_media(media: VideoMedia, range_header: str) -> StreamingResponse:
    selected = _requested_range(range_header, media.size_bytes)
    start, stop = selected if selected is not None else (0, media.size_bytes)
    length = stop - start
    headers = {**NO_STORE, "Accept-Ranges": "bytes", "Content-Length": str(length)}
    if selected is not None:
        headers["Content-Range"] = f"bytes {start}-{stop - 1}/{media.size_bytes}"
    return StreamingResponse(
        _read_bytes(media.file, start, length),
        media_type="video/mp4",
        status_code=206 if selected is not None else 200,
        headers=headers,
    )
