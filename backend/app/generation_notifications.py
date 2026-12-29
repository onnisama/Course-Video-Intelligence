"""通过 AuraBot 通知本课已绑定的教师和助教。"""

from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import re
from typing import Literal
from uuid import UUID

import httpx
from httpx import Client
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.course_members import list_active_course_staff_ids

_LOG = logging.getLogger(__name__)
_QQ_NUMBER = re.compile(r"[1-9][0-9]{4,11}")
type GenerationResult = Literal["succeeded", "failed"]
_MESSAGES: dict[GenerationResult, str] = {
    "succeeded": "字幕与章节生成完成，待审核。",
    "failed": "本次视频生成失败，请登录平台查看。",
}


@dataclass(frozen=True)
class AuraBotNotifier:
    origin: httpx.URL
    token: str = field(repr=False)
    dsh_cookie: str = field(repr=False)
    bindings: dict[UUID, str] = field(repr=False)

    def notify(self, engine: Engine, course_id: UUID, task_id: UUID, result: GenerationResult) -> None:
        if not self.bindings:
            return
        try:
            staff = list_active_course_staff_ids(engine, course_id)
        except SQLAlchemyError:
            _LOG.warning("无法查询生成通知收件人，任务 %s", task_id)
            return
        targets = dict.fromkeys(self.bindings[user_id] for user_id in staff if user_id in self.bindings)
        if not targets:
            return
        headers = {"Authorization": f"Bearer {self.token}"}
        if self.dsh_cookie:
            headers["Cookie"] = self.dsh_cookie
        text = f"[CourseMind 演示] {_MESSAGES[result]} 任务 {task_id}"
        with Client(timeout=10, trust_env=False) as client:
            accepted = sum(self._send(client, headers, qq, text, task_id) for qq in targets)
        _LOG.info("AuraBot 生成通知任务 %s，状态 %s，收件人数 %d，受理 %d", task_id, result, len(targets), accepted)

    def _send(self, client: Client, headers: dict[str, str], qq: str, text: str, task_id: UUID) -> bool:
        try:
            response = client.post(
                self.origin.copy_with(path="/aurabot/api/open/send"), headers=headers,
                json={"target": f"private:{qq}", "text": text},
            )
            response.raise_for_status()
            receipt = response.json()
        except (httpx.HTTPError, ValueError) as error:
            _LOG.warning("AuraBot 未确认受理生成通知，任务 %s，类别 %s", task_id, type(error).__name__)
            return False
        # 此版本的发送回执没有 QQ 消息 ID，也可能由网关排队，因此只记录 AuraBot 受理。
        if isinstance(receipt, dict) and receipt.get("ok") is True and receipt.get("message") == "发出去了":
            return True
        _LOG.warning("AuraBot 未确认受理生成通知，任务 %s", task_id)
        return False


def configured_notifier(settings: dict[str, str | None]) -> AuraBotNotifier | None:
    origin_value = (settings.get("AURABOT_ORIGIN") or "").strip()
    token = (settings.get("AURABOT_TOKEN") or "").strip()
    cookie = (settings.get("AURABOT_DSH_COOKIE") or "").strip()
    bindings_path = (settings.get("AURABOT_QQ_BINDINGS_PATH") or "").strip()
    if not (origin_value or token or cookie or bindings_path):
        return None
    try:
        origin = httpx.URL(origin_value)
        if (
            origin.scheme not in ("http", "https") or origin.host not in ("127.0.0.1", "::1")
            or origin.path != "/" or origin.userinfo or origin.query or origin.fragment
            or (origin.port is not None and not 1 <= origin.port <= 65535)
            or not token or not _valid_header_value(token) or not _valid_header_value(cookie) or not bindings_path
        ):
            raise ValueError
        bindings = _read_bindings(Path(bindings_path))
    except (httpx.InvalidURL, ValueError, OSError):
        _LOG.warning("AuraBot 通知配置无效，已停用演示通知")
        return None
    return AuraBotNotifier(origin, token, cookie, bindings)


def _read_bindings(path: Path) -> dict[UUID, str]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError
    bindings: dict[UUID, str] = {}
    for user_id, qq in raw.items():
        uid = UUID(user_id)
        if uid in bindings or not isinstance(qq, str) or not _QQ_NUMBER.fullmatch(qq):
            raise ValueError
        bindings[uid] = qq
    return bindings


def _valid_header_value(value: str) -> bool:
    return all(" " <= character <= "~" for character in value)
