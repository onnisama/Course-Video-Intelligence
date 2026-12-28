"""从后端配置选择识别服务，DeepSeek 与百炼分别持有自己的连接及凭据。"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import logging
from time import monotonic
from uuid import UUID

import httpx
from sqlalchemy.engine import Connection, Engine

from app import bailian_asr
from app.generation_runner import run_generation
from app.generation_tasks import GenerationRequest
from app.generation_worker import CheckSend, GenerationOutcome
from app.processing_authorization import DataCategory, ProcessingAuthorizationError, Service
from app.tongji_generation import DEEPSEEK, TongjiServices

_LOG = logging.getLogger(__name__)


def _timeout(settings: dict[str, str | None], name: str, default: int) -> int:
    try:
        value = int(settings.get(name) or default)
        if 0 < value <= 1800:
            return value
    except ValueError:
        pass
    raise ValueError(f"{name} 必须是 1 至 1800 的整数秒。") from None


def _key(settings: dict[str, str | None], name: str) -> str:
    value = (settings.get(name) or "").strip()
    return value if value.isascii() and value.isprintable() and " " not in value else ""


# 由授权模块按视频和原授权 ID 提供教师确认的接收方。服务类别和部署配置不能充当授权。
type RecipientLookup = Callable[[Connection, UUID, UUID], Mapping[str, str] | None]


@dataclass(frozen=True)
class ExternalProcessor:
    asr: bailian_asr.BailianASR
    school_key: str = field(repr=False)
    llm_timeout: int
    recipients_for: RecipientLookup | None
    transport: httpx.BaseTransport | None = field(repr=False)

    def require_recipients(self, db: Connection, video_id: UUID, authorization_id: UUID) -> None:
        recipients = self.recipients_for(db, video_id, authorization_id) if self.recipients_for else None
        if not recipients or recipients.get("asr") != "bailian" or recipients.get("llm") != "tongji":
            raise ProcessingAuthorizationError(409, "AUTHORIZATION_SCOPE_INSUFFICIENT")

    def __call__(self, request: GenerationRequest, *, engine: Engine, check_send: CheckSend) -> GenerationOutcome:
        def verify(job: GenerationRequest, service: Service, category: DataCategory) -> None:
            if check_send(job, service, category) is not None:
                raise ProcessingAuthorizationError(409, "AUTHORIZATION_SCOPE_INSUFFICIENT")
            with engine.connect() as db:
                self.require_recipients(db, job.video_id, job.authorization_id)

        started = monotonic()
        with httpx.Client(
            headers={"Authorization": f"Bearer {self.school_key}"}, transport=self.transport, trust_env=False,
        ) as client:
            school = TongjiServices(client, self.llm_timeout)
            outcome = run_generation(request, engine=engine, check_send=verify, asr=self.asr, llm=school)
        _LOG.info(
            "生成任务 task_id=%s asr=%s llm=%s outcome=%s elapsed_ms=%.1f",
            request.task_id, bailian_asr.MODEL, DEEPSEEK,
            outcome if isinstance(outcome, str) else type(outcome).__name__, (monotonic() - started) * 1000,
        )
        return outcome


def configured_processor(
    settings: dict[str, str | None], *, recipients_for: RecipientLookup | None = None,
    transport: httpx.BaseTransport | None = None,
) -> ExternalProcessor | None:
    """未同时启用百炼和学校服务时拒绝受理，绝不回退到另一接收方。"""
    if settings.get("GENERATION_PROVIDER") != "tongji" or settings.get("ASR_PROVIDER") != "bailian":
        return None
    school_key = _key(settings, "TONGJI_AGI_API_KEY")
    key = _key(settings, "BAILIAN_API_KEY")
    workspace = (settings.get("BAILIAN_WORKSPACE_ID") or "").strip()
    model = settings.get("BAILIAN_ASR_MODEL") or bailian_asr.MODEL
    if not school_key or not key or not workspace or model != bailian_asr.MODEL:
        _LOG.warning("生成服务配置不完整或模型不匹配，暂停受理生成任务。")
        return None
    asr = bailian_asr.BailianASR(workspace, key, _timeout(settings, "BAILIAN_ASR_TIMEOUT_SECONDS", 900))
    return ExternalProcessor(
        asr, school_key, _timeout(settings, "DEEPSEEK_TIMEOUT_SECONDS", 180), recipients_for, transport,
    )
