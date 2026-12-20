"""本地 MP4 读取约束和生成任务的音频提取。"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryFile
import wave

from app.database import load_settings

# 上传检查与生成均只读取本地 MP4，禁用容器内的外部数据引用。
MOV_INPUT = ("-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0", "-protocol_whitelist", "file")


class MediaError(Exception):
    """媒体不可用，或工具未产生可用结果。"""


@dataclass(frozen=True)
class AudioTiming:
    duration_seconds: Decimal
    offset_seconds: Decimal


def _read_timing(report: bytes) -> AudioTiming:
    """FFprobe 的 format.start_time 是原文件的播放起点，音轨可以稍后才开始。"""
    try:
        data = json.loads(report)
        streams = data["streams"]
        if not any(
            s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
            for s in streams
        ):
            raise MediaError("未找到视频轨道。")
        audio = next((s for s in streams if s["codec_type"] == "audio"), None)
        if audio is None:
            raise MediaError("原视频缺少音轨。")
        duration = Decimal(data["format"]["duration"])
        origin = Decimal(data["format"]["start_time"])
        start = Decimal(audio["start_time"])
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise MediaError("无法读取视频时长或音轨时间。") from exc
    if not duration.is_finite() or duration <= 0:
        raise MediaError("视频时长无效。")
    if not origin.is_finite() or not start.is_finite() or start - origin >= duration:
        raise MediaError("音轨起点无效。")
    return AudioTiming(duration, start - origin)


def extract_audio(source: Path, destination: Path) -> AudioTiming:
    """将首条音轨提取为单声道 16 kHz PCM。调用方负责临时目录的生命周期。"""
    settings = load_settings()
    ffprobe = settings.get("FFPROBE_PATH") or "ffprobe"
    ffmpeg = settings.get("FFMPEG_PATH") or "ffmpeg"
    with TemporaryFile() as errors:
        probe = subprocess.run(
            [
                ffprobe, "-v", "error", *MOV_INPUT, "-show_entries",
                "format=duration,start_time:stream=codec_type,start_time:stream_disposition=attached_pic",
                "-of", "json", "-i", str(source),
            ],
            stdout=subprocess.PIPE, stderr=errors, timeout=60, check=False,
        )
        if probe.returncode or errors.tell():
            raise MediaError("无法读取原视频。")
        timing = _read_timing(probe.stdout)
        decoded = subprocess.run(
            [
                ffmpeg, "-nostdin", "-v", "error", "-xerror", "-abort_on", "empty_output_stream",
                *MOV_INPUT, "-err_detect", "explode", "-i", str(source),
                "-map", "0:a:0", "-map_metadata", "-1", "-ac", "1", "-ar", "16000",
                "-c:a", "pcm_s16le", "-f", "wav", str(destination),
            ],
            stdout=subprocess.DEVNULL, stderr=errors, timeout=300, check=False,
        )
        # FFmpeg 可能报告解码错误但仍以 0 退出。
        if decoded.returncode or errors.tell():
            raise MediaError("音频提取失败。")
    try:
        with wave.open(str(destination), "rb") as wav:
            if not wav.readframes(1):
                raise MediaError("提取的音频为空。")
    except (wave.Error, EOFError) as exc:
        raise MediaError("提取的音频无效。") from exc
    return timing
