"""#86 媒体处理步骤。后台任务由 generation_runner.run_generation 统一接收。"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from decimal import Decimal
import logging
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Annotated, BinaryIO, Protocol, TypedDict, runtime_checkable
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator

from app.generation_tasks import GenerationRequest
from app.generation_worker import CheckSend, DispatchAction
from app.media_tools import AudioTiming, MediaError, extract_audio
from app.processing_authorization import DataCategory, ProcessingAuthorizationError, Service
from app.video_playback import VideoMediaUnavailable, open_media

_LOGGER = logging.getLogger(__name__)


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


class DispatchStopped(Exception):
    """任务已过期或已有结果，调用方不应把它记成生成失败。"""

    def __init__(self, action: DispatchAction) -> None:
        super().__init__(action)
        self.action = action


def authorization_failure(error: ProcessingAuthorizationError) -> GenerationError:
    # 仅允许固定提示进入任务记录，不能回传底层异常或第三方响应。
    reason = {
        "AUTHORIZATION_MISSING": "外发授权缺失、已撤销或已被续签替换，请重新确认授权后使用原视频重试。",
        "AUTHORIZATION_EXPIRED": "外发授权已过期，请续签后使用原视频重试。",
        "AUTHORIZATION_SCOPE_INSUFFICIENT": "外发授权范围不足，请重新确认接收平台、处理用途和数据范围后重试。",
    }.get(error.code, "暂时无法核对外发授权，请稍后重试。")
    return GenerationError("authorization", reason)


class NumberedText(TypedDict):
    sequence_no: int
    text: str


class SpeechRecognizer(Protocol):
    def transcribe(self, audio: BinaryIO) -> object: ...


@runtime_checkable
class StreamingRecognizer(Protocol):
    def transcribe_stream(self, audio: BinaryIO, *, recheck: Callable[[], None]) -> object: ...


class ChapterGenerator(Protocol):
    def generate_chapters(self, numbered_text: list[NumberedText]) -> object: ...


@runtime_checkable
class SubtitleEditor(ChapterGenerator, Protocol):
    def edit_subtitles(self, lines: list[NumberedText]) -> object: ...


class InvalidResponse(Exception):
    """服务商协议错误，禁止将原始响应带入错误原因。"""


class RateLimited(Exception):
    """服务商限流。"""


class _ProviderItem(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", allow_inf_nan=False, str_strip_whitespace=True, hide_input_in_errors=True,
    )

    @field_validator("*")
    @classmethod
    def reject_nul(cls, value: object) -> object:
        # PostgreSQL 文本不接受 NUL，识别结果在交给章节生成服务前就应拦截。
        if isinstance(value, str):
            if "\x00" in value:
                raise ValueError("生成文本包含空字符。")
            value.encode("utf-8")
        return value


class _Transcript(_ProviderItem):
    text: str = Field(min_length=1)
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(gt=0)


class _EditedLine(_ProviderItem):
    id: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=8000)


class _ChapterRange(_ProviderItem):
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(min_length=1, max_length=2000)
    first_sequence_no: int = Field(ge=1)
    last_sequence_no: int = Field(ge=1)


_TRANSCRIPT = TypeAdapter(Annotated[list[_Transcript], Field(min_length=1, strict=True)])
_EDITS = TypeAdapter(list[_EditedLine])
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
    expected_first = 1
    for number, item in enumerate(ranges, 1):
        first, last = item.first_sequence_no, item.last_sequence_no
        if not first <= last <= len(segments) or first != expected_first:
            raise GenerationError("validation", "章节引用的字幕序号无效。")
        expected_first = last + 1
        # 字幕已按起点排序，存在重叠时最后一条不一定最晚结束。
        start = segments[first - 1].start_seconds
        end = max(segment.end_seconds for segment in segments[first - 1:last])
        chapters.append(Chapter(number, item.title, item.summary, start, end))
    if ranges[-1].last_sequence_no != len(segments):
        raise GenerationError("validation", "章节未覆盖全部字幕。")
    return tuple(chapters)


def _authorize(request: GenerationRequest, check_send: CheckSend, service: Service, label: str) -> None:
    category: DataCategory = "audio" if service == "asr" else "subtitle_text"
    try:
        # A 的校验成功时返回 None。异常或意外返回值一律停止外发。
        if check_send(request, service, category) is not None:
            raise PermissionError
    except DispatchStopped:
        raise
    except ProcessingAuthorizationError as exc:
        raise authorization_failure(exc) from None
    except PermissionError:
        raise GenerationError("authorization", f"{label}授权不足，请重新确认授权。") from None
    except Exception:
        raise GenerationError("authorization", f"暂时无法核对{label}授权，请稍后重试。") from None


def _send[Result](
    request: GenerationRequest, check_send: CheckSend, service: Service,
    send: Callable[[], object], validate: Callable[[object], Result],
    *, stage: str | None = None,
) -> Result:
    label = stage or ("语音识别" if service == "asr" else "章节生成")
    _authorize(request, check_send, service, label)
    started = monotonic()
    try:
        try:
            raw = send()
        except (DispatchStopped, GenerationError):
            # 流式连接期间仍须复核授权和当前任务，保留中途停止的原因。
            raise
        except InvalidResponse:
            raise GenerationError("validation", f"{label}服务返回的内容无效，请使用原视频重试。") from None
        except RateLimited:
            raise GenerationError("rate_limit", f"{label}服务暂时受限，请稍后重试或联系管理员核对额度。") from None
        except TimeoutError:
            raise GenerationError("timeout", f"{label}超时，请稍后重试。") from None
        except Exception:
            raise GenerationError(service, f"{label}服务调用失败，请稍后重试。") from None
        result = validate(raw)
        _LOGGER.info(
            "生成服务完成 task_id=%s service=%s stage=%s elapsed_ms=%.1f",
            request.task_id, service, label, (monotonic() - started) * 1000,
        )
        return result
    except GenerationError as failure:
        # 原始响应和异常堆栈可能含课程内容或凭据，仅记录固定分类与调用耗时。
        _LOGGER.warning(
            "生成服务失败 task_id=%s service=%s stage=%s kind=%s elapsed_ms=%.1f",
            request.task_id, service, label, failure.kind, (monotonic() - started) * 1000,
        )
        raise


_EDIT_BATCH_SIZE = 50
_EDIT_CHAR_LIMIT = 8_000
_TRANSCRIPT_CHAR_LIMIT = 120_000


def _edit_batches(segments: tuple[SubtitleSegment, ...]) -> Iterator[list[NumberedText]]:
    # 整稿先验完再发，后面某条超限时不消耗前面批次的额度。
    if any(len(item.text) > _EDIT_CHAR_LIMIT for item in segments):
        raise GenerationError("validation", "单条字幕超过校正长度限制。")
    if sum(len(item.text) for item in segments) > _TRANSCRIPT_CHAR_LIMIT:
        raise GenerationError("validation", "字幕超过 12 万字符的处理上限，请缩短视频后再试。")
    batch: list[NumberedText] = []
    size = 0
    for item in segments:
        if len(batch) == _EDIT_BATCH_SIZE or size + len(item.text) > _EDIT_CHAR_LIMIT:
            yield batch
            batch, size = [], 0
        batch.append(NumberedText(sequence_no=item.sequence_no, text=item.text))
        size += len(item.text)
    if batch:
        yield batch


def _edited_text(raw: object, batch: list[NumberedText]) -> list[str]:
    try:
        edits = _EDITS.validate_python(raw, strict=True)
    except ValidationError:
        raise GenerationError("validation", "字幕校对结果缺少有效编号或文本。") from None
    if [line.id for line in edits] != [line["sequence_no"] for line in batch]:
        raise GenerationError("validation", "字幕校对结果与本批字幕编号不一致。")
    if any(len(line.text) > max(80, 2.5 * len(source["text"]) + 20) for line, source in zip(edits, batch)):
        raise GenerationError("validation", "字幕校对结果出现异常扩写。")
    return [line.text for line in edits]


def _edit_lines(
    request: GenerationRequest, check_send: CheckSend, llm: SubtitleEditor,
    segments: tuple[SubtitleSegment, ...],
) -> tuple[SubtitleSegment, ...]:
    corrected: list[SubtitleSegment] = []
    size = 0
    for batch in _edit_batches(segments):
        texts = _send(
            request, check_send, "llm", lambda: llm.edit_subtitles(batch),
            lambda raw: _edited_text(raw, batch), stage="字幕校正",
        )
        size += sum(map(len, texts))
        if size > _TRANSCRIPT_CHAR_LIMIT:
            raise GenerationError("validation", "校正稿超过 12 万字符的处理上限，请缩短视频后再试。")
        # 字词时间和序号由本地转写步骤确定，模型只替换同一位置的文字。
        start = len(corrected)
        corrected.extend(replace(s, text=t) for s, t in zip(segments[start:start + len(batch)], texts, strict=True))
    return tuple(corrected)


@contextmanager
def _audio(request: GenerationRequest) -> Iterator[tuple[Path, AudioTiming]]:
    with TemporaryDirectory(prefix="video-generation-") as folder:
        wav = Path(folder) / "audio.wav"
        with open_media(request.storage_key) as media:
            timing = extract_audio(Path(media.file.name), wav)
        yield wav, timing


type Recognizer = SpeechRecognizer | StreamingRecognizer


def _stream_subtitles(
    request: GenerationRequest, check_send: CheckSend, asr: StreamingRecognizer, llm: SubtitleEditor,
) -> tuple[tuple[SubtitleSegment, ...], AudioTiming]:
    def recheck() -> None:
        _authorize(request, check_send, "asr", "语音识别")

    with _audio(request) as (wav, timing), wav.open("rb") as audio:
        segments = _send(
            request, check_send, "asr", lambda: asr.transcribe_stream(audio, recheck=recheck),
            lambda raw: _subtitles(raw, timing),
        )
    return _edit_lines(request, check_send, llm, segments), timing


def generate_content(
    request: GenerationRequest, *, check_send: CheckSend, asr: Recognizer, llm: ChapterGenerator,
) -> GeneratedContent:
    """一次流式识别、逐批校正和一次全稿分章。适配器内部不得隐式重发。"""
    if not {"asr", "llm"}.issubset(request.services):
        raise GenerationError("authorization", "完整生成需要同时授权语音识别与章节生成。")
    try:
        if isinstance(asr, StreamingRecognizer):
            if not isinstance(llm, SubtitleEditor):
                raise GenerationError("llm", "字幕校对服务尚未配置。")
            segments, timing = _stream_subtitles(request, check_send, asr, llm)
        else:
            with _audio(request) as (wav, timing), wav.open("rb") as audio:
                segments = _send(
                    request, check_send, "asr", lambda: asr.transcribe(audio), lambda raw: _subtitles(raw, timing),
                )
    except MediaError as exc:
        raise GenerationError("media", str(exc)) from None
    except TimeoutExpired:
        raise GenerationError("timeout", "读取视频或提取音频超时，请稍后重试。") from None
    except (VideoMediaUnavailable, OSError):
        raise GenerationError("media", "无法读取原视频或处理临时音频，请检查媒体文件和处理环境。") from None

    numbered = [NumberedText(sequence_no=item.sequence_no, text=item.text) for item in segments]
    chapters = _send(
        request, check_send, "llm", lambda: llm.generate_chapters(numbered), lambda raw: _chapters(raw, segments),
    )
    return GeneratedContent(request.task_id, request.video_id, timing.duration_seconds, segments, chapters)
