"""#33 隔离压测专用。保留真实生成流水线，只模拟语音识别、字幕校正和分章。"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
import logging
from math import isfinite
from threading import BoundedSemaphore
from time import monotonic, sleep
from typing import BinaryIO
import wave

from sqlalchemy.engine import Engine

from app.generation_runner import run_generation
from app.generation_tasks import GenerationRequest
from app.generation_worker import CheckSend, GenerationOutcome, GenerationProcessor
from app.video_generation import NumberedText

_LOG = logging.getLogger("uvicorn.error")
_SEGMENT_SECONDS = 10
_CHAPTER_SIZE = 30


class _LocalServices:
    """每个任务独享。即使校正分成多批，模拟等待总量仍是配置的秒数。"""

    def __init__(self, delay: float):
        self.delay = delay

    def transcribe_stream(self, audio: BinaryIO, *, recheck: Callable[[], None]) -> list[dict]:
        with wave.open(audio, "rb") as wav:
            rate, frames = wav.getframerate(), wav.getnframes()
            if (rate, wav.getnchannels(), wav.getsampwidth()) != (16000, 1, 2) or not frames:
                raise ValueError("需要 FFmpeg 提取的单声道 16 kHz PCM 音频。")
            wav.setpos(frames - 1)
            if len(wav.readframes(1)) != 2:
                raise ValueError("音频未完整写入。")
        sleep(self.delay * 0.6)
        recheck()
        step = _SEGMENT_SECONDS * rate
        return [
            {"text": f"合成讲解第 {index} 段", "start_seconds": start / rate,
             "end_seconds": min(start + step, frames) / rate}
            for index, start in enumerate(range(0, frames, step), 1)
        ]

    def edit_subtitles(self, lines: list[NumberedText]) -> list[dict]:
        if lines[0]["sequence_no"] == 1:
            sleep(self.delay * 0.2)
        return [{"id": line["sequence_no"], "text": line["text"] + "。"} for line in lines]

    def generate_chapters(self, numbered_text: list[NumberedText]) -> list[dict]:
        sleep(self.delay * 0.2)
        return [
            {"title": f"合成章节 {index}", "summary": "本章用于验证后台生成与检索并行执行。",
             "first_sequence_no": start, "last_sequence_no": min(start + _CHAPTER_SIZE - 1, len(numbered_text))}
            for index, start in enumerate(range(1, len(numbered_text) + 1, _CHAPTER_SIZE), 1)
        ]


def build_processor(settings: Mapping[str, str | None]) -> GenerationProcessor:
    """由 perf_app 显式注入，限制单个后端进程内同时进行的音频提取和生成。"""
    if settings.get("PERF_MOCK_GENERATION") != "1":
        raise ValueError("仅在隔离压测开启 PERF_MOCK_GENERATION=1 时使用。")
    delay = float(settings.get("PERF_MOCK_DELAY_SECONDS") or 30)
    limit = int(settings.get("PERF_MOCK_MAX_CONCURRENCY") or 1)
    if not isfinite(delay) or not 0 <= delay <= 600 or not 1 <= limit <= 4:
        raise ValueError("模拟等待应为 0–600 秒，单进程并发上限应为 1–4。")
    slots = BoundedSemaphore(limit)

    def process(request: GenerationRequest, *, engine: Engine, check_send: CheckSend) -> GenerationOutcome:
        with slots:
            started = datetime.now(UTC)
            tick = monotonic()
            services = _LocalServices(delay)
            try:
                return run_generation(request, engine=engine, check_send=check_send, asr=services, llm=services)
            finally:
                # 数据库记录的是受理到回报。另记实际占用处理槽的时间，排队时间不能算作执行。
                _LOG.info(
                    "perf33 task=%s start=%s end=%s elapsed_s=%.3f",
                    request.task_id, started.isoformat(), datetime.now(UTC).isoformat(), monotonic() - tick,
                )

    return process
