"""#86 固定的本地联调样例。媒体工具真实运行，两项服务均无网络调用。"""

from pathlib import Path
import subprocess
from typing import BinaryIO
import wave

from app.video_generation import NumberedText


def make_sample(destination: Path, *, audio_delay: float | None = 0) -> None:
    """生成 12 秒测试图与正弦波。传 None 可构造无音轨的异常样片。"""
    sound = [] if audio_delay is None else [
        "-itsoffset", str(audio_delay), "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
    ]
    destination.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=12",
            *sound, "-t", "12", "-c:v", "libx264", "-threads", "1", "-c:a", "aac",
            "-movflags", "+faststart", str(destination),
        ],
        timeout=30, check=True,
    )


class SampleASR:
    """读取真实的提取结果，按联调约定返回两条固定字幕。"""

    def transcribe(self, audio: BinaryIO) -> list[dict]:
        with wave.open(audio, "rb") as wav:
            assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)
            frames = wav.readframes(wav.getnframes())
            assert abs(len(frames) / 32000 - 12) < 0.05
            assert any(frames)
        return [
            {"text": "今天介绍软件测试的目的。", "start_seconds": 0, "end_seconds": 5},
            {"text": "我们用一个例子说明边界值测试。", "start_seconds": 5, "end_seconds": 12},
        ]


class SampleLLM:
    def generate_chapters(self, numbered_text: list[NumberedText]) -> list[dict]:
        assert numbered_text == [
            {"sequence_no": 1, "text": "今天介绍软件测试的目的。"},
            {"sequence_no": 2, "text": "我们用一个例子说明边界值测试。"},
        ]
        return [{
            "title": "软件测试与边界值",
            "summary": "介绍软件测试的目的，并引出边界值测试。",
            "first_sequence_no": 1, "last_sequence_no": 2,
        }]
