"""#86 内部生成步骤。只返回完整的候选内容，写库与任务完成确认由后续步骤执行。"""

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from typing import Annotated, BinaryIO, Literal, Protocol, TypedDict
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from app.media_tools import AudioTiming, MediaError, extract_audio
from app.video_playback import VideoMediaUnavailable, open_media


@dataclass(frozen=True, kw_only=True)
class GenerationRequest:
    task_id: UUID
    video_id: UUID
    course_id: UUID
    storage_key: str = field(repr=False)
    attempt_no: int
    authorization_id: UUID
    services: tuple[str, ...]


@dataclass(frozen=True)
class SubtitleSegment:
    sequence_no: int
    text: str
    start_seconds: Decimal
    end_seconds: Decimal


@dataclass(frozen=True)
class Chapter:
    sequence_no: int
    title: str
    summary: str
    start_seconds: Decimal
    end_seconds: Decimal


@dataclass(frozen=True)
class GeneratedContent:
    result_batch_id: UUID
    video_id: UUID
    duration_seconds: Decimal
    subtitle_segments: tuple[SubtitleSegment, ...]
    chapters: tuple[Chapter, ...]


class GenerationError(Exception):
    """供任务模块区分失败原因，不回传工具路径、服务凭据或原始响应。"""

    def __init__(self, kind: str, reason: str) -> None:
        super().__init__(reason)
        self.kind = kind
        self.failure_reason = reason


class NumberedText(TypedDict):
    sequence_no: int
    text: str


class SpeechRecognizer(Protocol):
    def transcribe(self, audio: BinaryIO) -> object: ...


class ChapterGenerator(Protocol):
    def generate_chapters(self, numbered_text: list[NumberedText]) -> object: ...


CheckSend = Callable[[GenerationRequest, str, str], None]


class _ProviderItem(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", allow_inf_nan=False, str_strip_whitespace=True, hide_input_in_errors=True,
    )


class _Transcript(_ProviderItem):
    text: str = Field(min_length=1)
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(gt=0)


class _ChapterRange(_ProviderItem):
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(min_length=1, max_length=2000)
    first_sequence_no: int = Field(ge=1)
    last_sequence_no: int = Field(ge=1)


_TRANSCRIPT = TypeAdapter(Annotated[list[_Transcript], Field(min_length=1, strict=True)])
_CHAPTERS = TypeAdapter(Annotated[list[_ChapterRange], Field(min_length=1, strict=True)])


def _subtitles(raw: object, timing: AudioTiming) -> tuple[SubtitleSegment, ...]:
    try:
        lines = _TRANSCRIPT.validate_python(raw)
    except ValidationError:
        raise GenerationError("validation", "语音识别结果缺少有效字幕，请检查文本和时间戳。") from None

    lines.sort(key=lambda item: item.start_seconds)
    segments = []
    for number, line in enumerate(lines, 1):
        # 语音识别按音频起点计时。以十进制秒换算，避免浮点相加让末帧越界。
        start = Decimal(str(line.start_seconds)) + timing.offset_seconds
        end = Decimal(str(line.end_seconds)) + timing.offset_seconds
        if not 0 <= start < end <= timing.duration_seconds:
            raise GenerationError("validation", "字幕起止时间无效或超出视频时长。")
        segments.append(SubtitleSegment(number, line.text, start, end))
    return tuple(segments)


def _chapters(raw: object, segments: tuple[SubtitleSegment, ...]) -> tuple[Chapter, ...]:
    try:
        ranges = _CHAPTERS.validate_python(raw)
    except ValidationError:
        raise GenerationError("validation", "章节结果无效，请检查标题、摘要和字幕序号。") from None

    ranges.sort(key=lambda item: item.first_sequence_no)
    chapters = []
    for number, item in enumerate(ranges, 1):
        first, last = item.first_sequence_no, item.last_sequence_no
        if not first <= last <= len(segments):
            raise GenerationError("validation", "章节引用的字幕序号无效。")
        # 字幕已按起点排序，存在重叠时最后一条不一定最晚结束。
        start = segments[first - 1].start_seconds
        end = max(segment.end_seconds for segment in segments[first - 1:last])
        chapters.append(Chapter(number, item.title, item.summary, start, end))
    return tuple(chapters)


def _send(
    request: GenerationRequest, check_send: CheckSend, service: Literal["asr", "llm"],
    send: Callable[[], object],
) -> object:
    category, label = ("audio", "语音识别") if service == "asr" else ("subtitle_text", "章节生成")
    try:
        # 约定成功返回 None，拒绝时抛出 PermissionError。未知返回值也不能放行。
        if check_send(request, service, category) is not None:
            raise PermissionError
    except PermissionError:
        raise GenerationError("authorization", f"{label}授权不足，请重新确认授权。") from None
    except Exception:
        raise GenerationError("authorization", f"暂时无法核对{label}授权，请稍后重试。") from None
    try:
        return send()
    except TimeoutError:
        raise GenerationError("timeout", f"{label}超时，请稍后重试。") from None
    except Exception:
        raise GenerationError(service, f"{label}服务调用失败，请稍后重试。") from None


def generate_content(
    request: GenerationRequest, *, check_send: CheckSend, asr: SpeechRecognizer, llm: ChapterGenerator,
) -> GeneratedContent:
    """处理一次已受理的生成尝试。适配器每次只调用一次服务，不在内部自动重发。"""
    if not {"asr", "llm"}.issubset(request.services):
        raise GenerationError("authorization", "完整生成需要同时授权语音识别与章节生成。")
    try:
        with TemporaryDirectory(prefix="video-generation-") as folder:
            wav = Path(folder) / "audio.wav"
            with open_media(request.storage_key) as media:
                timing = extract_audio(Path(media.file.name), wav)
            with wav.open("rb") as audio:
                raw = _send(request, check_send, "asr", lambda: asr.transcribe(audio))
    except MediaError as exc:
        raise GenerationError("media", str(exc)) from None
    except TimeoutExpired:
        raise GenerationError("timeout", "读取视频或提取音频超时，请稍后重试。") from None
    except (VideoMediaUnavailable, OSError):
        raise GenerationError("media", "无法读取原视频或处理临时音频，请检查媒体文件和处理环境。") from None

    segments = _subtitles(raw, timing)
    numbered = [NumberedText(sequence_no=item.sequence_no, text=item.text) for item in segments]
    raw_chapters = _send(request, check_send, "llm", lambda: llm.generate_chapters(numbered))
    chapters = _chapters(raw_chapters, segments)
    return GeneratedContent(request.task_id, request.video_id, timing.duration_seconds, segments, chapters)
