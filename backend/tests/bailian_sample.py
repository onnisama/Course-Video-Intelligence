"""百炼双向流的本地替身，只有客户端发完 PCM 并结束任务后才返回最终句。"""

import asyncio
import json

SETTINGS = {
    "GENERATION_PROVIDER": "tongji", "TONGJI_AGI_API_KEY": "school-fixture",
    "ASR_PROVIDER": "bailian", "BAILIAN_WORKSPACE_ID": "ws-fixture", "BAILIAN_API_KEY": "speech-fixture",
    "BAILIAN_ASR_MODEL": "fun-asr-realtime",
}


def sentence():
    return {
        "sentence_id": 1, "sentence_end": True, "begin_time": 300, "end_time": 2800, "text": "今天讲测式。检查 ASR！",
        "words": [
            {"begin_time": 300, "end_time": 850, "text": "今天讲"},
            {"begin_time": 850, "end_time": 1230, "text": "测式", "punctuation": "。"},
            {"begin_time": 1590, "end_time": 1840, "text": "检查"},
            {"begin_time": 1900, "end_time": 2800, "text": "ASR", "punctuation": "！"},
        ],
    }


class Socket:
    def __init__(self, *results):
        self.results = results
        self.chunks = []
        self.commands = []
        self.closed = False

    async def __aenter__(self):
        self.events = asyncio.Queue()
        return self

    async def __aexit__(self, *_):
        self.closed = True

    def event(self, name, data=None, **header):
        self.events.put_nowait(json.dumps({
            "header": {"task_id": self.task, "event": name, **header},
            "payload": {} if data is None else {"output": {"sentence": data}},
        }))

    async def send(self, message):
        if isinstance(message, bytes):
            self.chunks.append(message)
            return
        command = json.loads(message)
        self.commands.append(command)
        if len(self.commands) == 1:
            self.task = command["header"]["task_id"]
            self.event("task-started")
            self.event("result-generated", {"heartbeat": True})
            self.event("result-generated", {"sentence_end": False, "text": "中间结果"})
        else:
            for result in self.results:
                self.event("result-generated", result)
            self.event("task-finished")

    async def recv(self):
        return await self.events.get()
