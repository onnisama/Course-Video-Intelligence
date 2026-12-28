"""#86 Fun-ASR 的本地协议、时间和配置回归。禁止向真实服务发送数据。"""

import asyncio
from io import BytesIO
from unittest.mock import Mock
import wave

import pytest

from app import bailian_asr as asr
from app.generation_providers import configured_processor
from app.video_generation import InvalidResponse, RateLimited
from tests.bailian_sample import SETTINGS, Socket, sentence


def audio(frames=48_007):
    buf = BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(b"\x01\x02" * frames)
    buf.seek(0)
    return buf


@pytest.fixture
def stream(monkeypatch):
    def run(ws, *, check=lambda: None, wav=None, timeout=2):
        connect = Mock(return_value=ws)
        monkeypatch.setattr(asr, "_DirectConnection", connect)
        provider = asr.BailianASR("ws-fixture", "speech-fixture", timeout)
        assert "speech-fixture" not in repr(provider)
        try:
            return provider.transcribe_stream(wav or audio(), recheck=check)
        finally:
            connect.assert_called_once()
            assert connect.call_args.args == ("wss://ws-fixture.cn-beijing.maas.aliyuncs.com/api-ws/v1/inference",)
            assert connect.call_args.kwargs["additional_headers"] == {"Authorization": "Bearer speech-fixture"}
            assert ws.closed
    return run


@pytest.mark.parametrize("name, value", [
    ("BAILIAN_API_KEY", ""), ("BAILIAN_API_KEY", "key\nbad"), ("BAILIAN_WORKSPACE_ID", ""),
    ("BAILIAN_ASR_MODEL", "other"), ("ASR_PROVIDER", "unknown"), ("TONGJI_AGI_API_KEY", ""),
    ("ASR_PROVIDER", ""), ("ASR_PROVIDER", "tongji"), ("GENERATION_PROVIDER", ""),
])
def test_invalid_provider_does_not_fall_back(name, value):
    assert configured_processor({**SETTINGS, name: value}) is None


def test_configuration_and_redirect_guards():
    with pytest.raises(ValueError, match="工作空间"):
        configured_processor({**SETTINGS, "BAILIAN_WORKSPACE_ID": "ws-other.example.invalid/"})
    with pytest.raises(ValueError, match="BAILIAN_ASR_TIMEOUT_SECONDS"):
        configured_processor({**SETTINGS, "BAILIAN_ASR_TIMEOUT_SECONDS": "-1"})
    err = Exception("no redirect")
    assert asr._DirectConnection.process_redirect(None, err) is err


def test_pcm_and_final_word_timestamps(stream):
    ws = Socket(sentence())
    assert stream(ws) == [
        {"text": "今天讲测式。", "start_seconds": 0.3, "end_seconds": 1.23},
        {"text": "检查 ASR！", "start_seconds": 1.59, "end_seconds": 2.8},
    ]
    start, finish = ws.commands
    assert start["header"] == {"action": "run-task", "task_id": ws.task, "streaming": "duplex"}
    assert start["payload"] == {
        "task_group": "audio", "task": "asr", "function": "recognition", "input": {},
        "model": "fun-asr-realtime", "parameters": {"sample_rate": 16000, "format": "pcm", "heartbeat": True},
    }
    assert finish["header"]["action"] == "finish-task" and finish["header"]["task_id"] == ws.task
    assert list(map(len, ws.chunks)) == [3200] * 30 + [14]
    assert b"".join(ws.chunks) == b"\x01\x02" * 48_007


def test_long_silence_heartbeat_preserves_last_sentence(stream):
    # 两段各 3 秒的合成有声 PCM，中间 30 秒静音。模拟服务在上传中途回传心跳。
    voiced = b"\x00\x20\x00\xe0" * 24_000
    audio_file = BytesIO()
    with wave.open(audio_file, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(voiced + bytes(30 * 32000) + voiced)
    audio_file.seek(0)
    last = {
        "sentence_id": 2, "sentence_end": True, "begin_time": 33000, "end_time": 35000,
        "text": "继续讲解。", "words": [
            {"begin_time": 33000, "end_time": 35000, "text": "继续讲解", "punctuation": "。"},
        ],
    }

    class Paused(Socket):
        async def send(self, message):
            await super().send(message)
            if isinstance(message, bytes):
                if len(self.chunks) == 30:
                    self.event("result-generated", sentence())
                elif len(self.chunks) == 180:
                    self.event("result-generated", {"heartbeat": True})

    ws = Paused(last)
    check = Mock()
    lines = stream(ws, wav=audio_file, check=check)
    assert ws.commands[0]["payload"]["parameters"]["heartbeat"] is True
    assert len(ws.chunks) == 360 and check.call_count == 4
    assert len(lines) == 3 and lines[0]["text"] == "今天讲测式。"
    assert lines[-1] == {"text": "继续讲解。", "start_seconds": 33, "end_seconds": 35}


def test_split_on_pause_or_length_without_splitting_words():
    words = [{"begin_time": i * 200, "end_time": (i + 1) * 200, "text": "测试"} for i in range(17)]
    words.append({"begin_time": 4000, "end_time": 4300, "text": "FFmpeg"})
    raw = asr._Sentence(sentence_id=1, begin_time=0, end_time=4300, words=words, text="测试" * 17 + "FFmpeg")
    items = asr._captions(raw)
    assert [i["text"] for i in items] == ["测试" * 13, "测试" * 4, "FFmpeg"]
    assert [i["start_seconds"] for i in items] == [0, 2.6, 4]
    assert [i["end_seconds"] for i in items] == [2.6, 3.4, 4.3]


@pytest.mark.parametrize("fault", [
    "empty", "bad_text", "missing_words", "missing_word", "timestamp", "overrun", "reversed", "overlap",
    "duplicate", "unfinished", "gap", "bad_id", "missing_end", "nul",
])
def test_reject_invalid_transcript(stream, fault):
    s = sentence()
    results = [s]
    if fault == "empty":
        results.clear()
    elif fault == "bad_text":
        s["text"] = "返回文字与字词不符"
    elif fault == "missing_words":
        s.pop("words")
    elif fault == "missing_word":
        s["words"].pop()
    elif fault == "timestamp":
        s["words"][0]["begin_time"] = True
    elif fault == "overrun":
        s["end_time"] = 3001
    elif fault == "reversed":
        s["words"][0]["end_time"] = 300
    elif fault == "overlap":
        s["words"][1]["begin_time"] = 800
    elif fault == "duplicate":
        results.append(s)
    elif fault == "unfinished":
        results.append({"text": "尾句", "sentence_end": False})
    elif fault == "gap":
        s["sentence_id"] = 2
    elif fault == "bad_id":
        s["sentence_id"] = True
    elif fault == "missing_end":
        s.pop("sentence_end")
    else:
        s["text"] += "\x00"
        s["words"][-1]["punctuation"] += "\x00"
    with pytest.raises(InvalidResponse):
        stream(Socket(*results))


@pytest.mark.parametrize("fault, expected", [
    ("limit", RateLimited), ("wrong_task", InvalidResponse), ("early_end", InvalidResponse),
    ("bad_json", InvalidResponse), ("timeout", TimeoutError), ("provider", RuntimeError),
    ("client_error", RuntimeError), ("provider_timeout", TimeoutError),
])
def test_stop_on_connection_error(stream, fault, expected):
    class Broken(Socket):
        async def recv(self):
            if fault == "timeout":
                await asyncio.Future()
            if fault == "bad_json":
                return "{"
            if fault == "wrong_task":
                return '{"header":{"task_id":"wrong","event":"task-started"}}'
            self.events = asyncio.Queue()
            if fault == "early_end":
                self.event("task-finished")
            elif fault in {"client_error", "provider_timeout"}:
                message = "invalid timeout setting" if fault == "client_error" else "request timeout after 23 seconds."
                self.event("task-failed", error_code="CLIENT_ERROR", error_message=message)
            else:
                self.event("task-failed", error_code="Throttling" if fault == "limit" else "Error",
                           error_message="private details")
            return await super().recv()

    ws = Broken()
    with pytest.raises(expected) as caught:
        stream(ws, timeout=0.2)
    assert "private details" not in str(caught.value)
    assert not ws.chunks and len(ws.commands) == 1


def test_recheck_after_handshake_and_during_long_audio(stream):
    ws = Socket(sentence())
    verify = Mock(side_effect=[None, PermissionError()])
    with pytest.raises(PermissionError):
        stream(ws, check=verify, wav=audio(160001))
    assert len(ws.chunks) == 100 and len(ws.commands) == 1
    assert verify.call_count == 2


def test_provider_finishing_during_upload_cannot_deliver_partial_subtitles(stream):
    class EndsEarly(Socket):
        async def send(self, message):
            await super().send(message)
            if len(self.chunks) == 1:
                self.event("result-generated", sentence())
                self.event("task-finished")

    ws = EndsEarly()
    with pytest.raises(InvalidResponse):
        stream(ws)
    assert len(ws.chunks) < 30 and len(ws.commands) == 1


def test_missing_asr_provider_never_falls_back():
    settings = {k: v for k, v in SETTINGS.items() if k != "ASR_PROVIDER"}
    assert configured_processor(settings) is None
    processor = configured_processor(SETTINGS)
    assert processor is not None
    assert "school-fixture" not in repr(processor) and "speech-fixture" not in repr(processor)
