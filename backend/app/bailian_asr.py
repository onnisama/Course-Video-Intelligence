"""百炼 Fun-ASR 的单次双向流。只上传 PCM，按最终字词时间在本地切分字幕。"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import json
import logging
import re
from typing import BinaryIO
from uuid import uuid4
import wave

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import InvalidStatus

from app.video_generation import InvalidResponse, RateLimited

MODEL = "fun-asr-realtime"
_RATE = 16_000
_PACKET = _RATE // 10  # 100 ms 单声道 PCM16
_LIMIT = 120_000
# 握手含凭据，数据帧含课程素材。禁用协议库的调试转储，应用层只记阶段与耗时。
_WIRE_LOG = logging.Logger("bailian.websocket")
_WIRE_LOG.disabled = True


class _DirectConnection(connect):
    def process_redirect(self, exc: Exception) -> Exception:
        # 禁止将 Authorization 随握手重定向发送至其他地址。
        return exc


class _Word(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    begin_time: int = Field(ge=0)
    end_time: int = Field(gt=0)
    text: str = Field(min_length=1)
    punctuation: str = ""


class _Sentence(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    sentence_id: int = Field(ge=1)
    begin_time: int = Field(ge=0)
    end_time: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=8000)
    words: list[_Word] = Field(min_length=1)


def _captions(sentence: _Sentence) -> list[dict]:
    """按原文切片以保留英文空格。字词可能跨多个字符，切点只能落在词边界。"""
    text = sentence.text
    positions = [i for i, c in enumerate(text) if not c.isspace()]
    joined = "".join(w.text + w.punctuation for w in sentence.words)
    if not positions or "\x00" in text or "".join(joined.split()) != "".join(text.split()):
        raise InvalidResponse
    limit = 26 if re.search(r"[\u3400-\u9fff]", text) else 72
    lines = []
    first = offset = 0
    previous_end = sentence.begin_time
    for index, word in enumerate(sentence.words):
        if not previous_end <= word.begin_time < word.end_time <= sentence.end_time:
            raise InvalidResponse
        previous_end = word.end_time
        length = len("".join((word.text + word.punctuation).split()))
        if not length:
            raise InvalidResponse
        if index == first:
            start = word.begin_time
            left = positions[offset]
        offset += length
        right = positions[offset - 1] + 1
        punct = text[right - 1]
        if index + 1 < len(sentence.words):
            following = sentence.words[index + 1]
            if not (
                punct in "。！？!?；;." or (punct in "，,：:" and right - left >= 6)
                or following.begin_time - word.end_time >= 500
                or following.end_time - start > 6000
                or right - left + len(following.text + following.punctuation) > limit
            ):
                continue
        lines.append({"text": text[left:right], "start_seconds": start / 1000, "end_seconds": previous_end / 1000})
        first = index + 1
    return lines


def _command(task: str, action: str) -> str:
    payload = {"input": {}}
    if action == "run-task":
        payload.update(task_group="audio", task="asr", function="recognition", model=MODEL,
                       parameters={"format": "pcm", "sample_rate": _RATE, "heartbeat": True})
    return json.dumps({"header": {"task_id": task, "action": action, "streaming": "duplex"}, "payload": payload})


async def _event(ws: ClientConnection, task: str) -> tuple[str, dict]:
    raw = await ws.recv()
    try:
        data = json.loads(raw)
        header = data["header"]
        if header["task_id"] != task or not isinstance(data.get("payload", {}), dict):
            raise InvalidResponse
        event = header["event"]
        if event == "task-failed":
            code = str(header.get("error_code", "")).lower()
            if code.startswith(("throttling", "ratequota", "limitrequests", "quotaexceeded", "429")):
                raise RateLimited
            # 服务端也会以通用 CLIENT_ERROR 表示请求超时。只识别约定前缀，不转发原文。
            message = header.get("error_message")
            if "timeout" in code or (
                code == "client_error" and isinstance(message, str)
                and re.match(r"\s*request\s+timeout\b", message, re.IGNORECASE)
            ):
                raise TimeoutError
            raise RuntimeError("语音识别失败")
        return event, data.get("payload", {})
    except (ValueError, KeyError, TypeError, RecursionError):
        raise InvalidResponse from None


async def _receive(ws: ClientConnection, task: str, frames: int, sent: asyncio.Event) -> list[dict]:
    lines = []
    count = size = last_end = 0
    unfinished = False
    while True:
        event, payload = await _event(ws, task)
        if event == "task-finished":
            if not sent.is_set() or not lines or unfinished:
                raise InvalidResponse
            return lines
        if event != "result-generated":
            raise InvalidResponse
        try:
            data = payload["output"]["sentence"]
            if data.get("heartbeat") is True:
                continue
            if data["sentence_end"] is False:
                unfinished = unfinished or bool(data.get("text"))
                continue
            if data["sentence_end"] is not True:
                raise InvalidResponse
            sentence = _Sentence.model_validate(data)
            sentence.text.encode("utf-8")
        except (KeyError, AttributeError, TypeError, ValidationError, UnicodeError):
            raise InvalidResponse from None
        count += 1
        size += len(sentence.text)
        if (sentence.sentence_id != count or size > _LIMIT or sentence.begin_time < last_end
                or sentence.end_time * _RATE > frames * 1000):
            raise InvalidResponse
        last_end = sentence.end_time
        lines.extend(_captions(sentence))
        unfinished = False


async def _upload(
    ws: ClientConnection, task: str, wav: wave.Wave_read, sent: asyncio.Event, recheck: Callable[[], None],
) -> None:
    for start in range(0, wav.getnframes(), _PACKET):
        # 握手后首包前再验一次，长连接每 10 秒音频复核当前任务和绑定授权。
        if start % (10 * _RATE) == 0:
            await asyncio.to_thread(recheck)
        n = min(_PACKET, wav.getnframes() - start)
        chunk = wav.readframes(n)
        if len(chunk) != n * 2:
            raise InvalidResponse
        await ws.send(chunk)
        await asyncio.sleep(0)  # 发送缓冲区未满时也及时消费服务端的结果和失败事件。
    sent.set()
    await ws.send(_command(task, "finish-task"))


@dataclass(frozen=True)
class BailianASR:
    workspace: str = field(repr=False)
    key: str = field(repr=False)
    timeout: int

    def __post_init__(self) -> None:
        if not re.fullmatch(r"ws-[a-z0-9-]{1,60}", self.workspace):
            raise ValueError("百炼工作空间 ID 无效。")

    def transcribe_stream(self, audio: BinaryIO, *, recheck: Callable[[], None]) -> list[dict]:
        try:
            with wave.open(audio, "rb") as wav:
                if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth(), wav.getcomptype()) != (
                    _RATE, 1, 2, "NONE",
                ) or not wav.getnframes():
                    raise InvalidResponse
                return asyncio.run(self._recognize(wav, recheck))
        except (wave.Error, EOFError):
            raise InvalidResponse from None
        except InvalidStatus as exc:
            if exc.response.status_code == 429:
                raise RateLimited from None
            raise RuntimeError("百炼连接失败") from None

    async def _recognize(self, wav: wave.Wave_read, recheck: Callable[[], None]) -> list[dict]:
        uri = f"wss://{self.workspace}.cn-beijing.maas.aliyuncs.com/api-ws/v1/inference"
        task = uuid4().hex
        async with asyncio.timeout(self.timeout), _DirectConnection(
            uri, additional_headers={"Authorization": f"Bearer {self.key}"}, proxy=None,
            open_timeout=20, close_timeout=2, compression=None, logger=_WIRE_LOG, max_size=1_048_576,
        ) as ws:
            await ws.send(_command(task, "run-task"))
            event, _ = await _event(ws, task)
            if event != "task-started":
                raise InvalidResponse
            sent = asyncio.Event()
            upload = asyncio.create_task(_upload(ws, task, wav, sent, recheck))
            receive = asyncio.create_task(_receive(ws, task, wav.getnframes(), sent))
            try:
                _, lines = await asyncio.gather(upload, receive)
                return lines
            finally:
                for job in (upload, receive):
                    job.cancel()
                await asyncio.gather(upload, receive, return_exceptions=True)
