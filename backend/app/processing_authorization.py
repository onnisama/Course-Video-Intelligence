"""视频级外发授权及任务受理、外部调用共用的校验。"""

from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator
import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine, RowMapping

from app import models

Service = Literal["asr", "llm"]
DataCategory = Literal["audio", "subtitle_text"]
_PROVIDER_DATA: dict[Service, DataCategory] = {"asr": "audio", "llm": "subtitle_text"}
_ALLOWED_RECIPIENTS: dict[Service, frozenset[str]] = {
    "asr": frozenset({"bailian"}),
    "llm": frozenset({"tongji"}),
}
_TABLE = models.external_processing_authorizations
_COLUMNS = _TABLE.c


class ProcessingPurpose(StrEnum):
    SUBTITLE_GENERATION = "subtitle_generation"
    SUBTITLE_AND_CHAPTER_GENERATION = "subtitle_and_chapter_generation"


class ProcessingAuthorizationError(Exception):
    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code


class AuthorizationScope(BaseModel):
    services: Annotated[list[Service], Field(min_length=1, max_length=2)]
    data_categories: Annotated[list[DataCategory], Field(min_length=1, max_length=2)]
    valid_until: AwareDatetime | None = None


class AuthorizationInput(AuthorizationScope):
    model_config = ConfigDict(extra="forbid")
    purpose: ProcessingPurpose
    recipients: dict[Service, str]

    @field_validator("services")
    @classmethod
    def check_services(cls, value: list[Service]) -> list[Service]:
        if value not in (["asr"], ["asr", "llm"]):
            raise ValueError("请选择 ASR 或 ASR 与 LLM。")
        return value

    @field_validator("data_categories")
    @classmethod
    def check_categories(cls, value: list[DataCategory]) -> list[DataCategory]:
        if len(set(value)) != len(value):
            raise ValueError("数据类别不能重复。")
        return value

    @model_validator(mode="after")
    def check_service_data_categories(self) -> "AuthorizationInput":
        required_data = {_PROVIDER_DATA[service] for service in self.services}
        if not required_data.issubset(self.data_categories):
            raise ValueError("数据范围必须覆盖选定服务所需的数据。")
        if set(self.recipients.keys()) != set(self.services):
            raise ValueError("接收平台必须与选定服务一一对应。")
        for service, recipient in self.recipients.items():
            if recipient not in _ALLOWED_RECIPIENTS[service]:
                raise ValueError("接收平台不受支持。")
        return self

    @field_validator("valid_until", mode="before")
    @classmethod
    def check_timestamp(cls, value: object) -> object:
        if value is not None and (
            not isinstance(value, str) or "T" not in value
        ):
            raise ValueError("截止时间须为带时区的日期时间。")
        return value


class AuthorizationRecord(AuthorizationScope):
    authorization_id: UUID
    confirmed_by: UUID
    confirmed_at: AwareDatetime
    revoked_at: None
    purpose: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    recipients: dict[str, str] | None = None

    @field_validator("confirmed_at", "valid_until", mode="before")
    @classmethod
    def normalize_timestamp(cls, value: datetime | None) -> datetime | None:
        return _utc(value) if value is not None else None


class NoAuthorization(BaseModel):
    authorization: None


def _utc(value: datetime) -> datetime:
    # SQLite 的测试数据库不保留时区，写入时统一使用 UTC。
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _require_video(connection: Connection, course_id: UUID, video_id: UUID, *, lock: bool = False) -> None:
    query = sa.select(models.videos.c.video_id).where(
        models.videos.c.course_id == course_id, models.videos.c.video_id == video_id,
    )
    if lock:
        # 首次确认尚无授权行可锁，以视频行串行化确认、续签和撤销。
        query = query.with_for_update()
    if connection.execute(query).scalar_one_or_none() is None:
        raise ProcessingAuthorizationError(404, "VIDEO_NOT_FOUND")


def _unrevoked(video_id: UUID) -> sa.ColumnElement[bool]:
    return sa.and_(_COLUMNS.video_id == video_id, _COLUMNS.revoked_at.is_(None))


def _is_expired(row: RowMapping, now: datetime) -> bool:
    expiry = row["valid_until"]
    return expiry is not None and _utc(expiry) <= now


def get_authorization(engine: Engine, course_id: UUID, video_id: UUID) -> AuthorizationRecord | NoAuthorization:
    with engine.connect() as connection:
        _require_video(connection, course_id, video_id)
        row = connection.execute(sa.select(_TABLE).where(_unrevoked(video_id))).mappings().one_or_none()
    if row is None or _is_expired(row, datetime.now(UTC)):
        return NoAuthorization(authorization=None)
    return AuthorizationRecord.model_validate(row)


def _revoke(connection: Connection, video_id: UUID, actor_id: UUID, now: datetime) -> None:
    connection.execute(
        _TABLE.update().where(_unrevoked(video_id)).values(revoked_at=now, revoked_by=actor_id)
    )


def confirm_authorization(
    engine: Engine, course_id: UUID, video_id: UUID, actor_id: UUID, scope: AuthorizationInput,
) -> AuthorizationRecord:
    with engine.begin() as connection:
        _require_video(connection, course_id, video_id, lock=True)
        now = datetime.now(UTC)
        try:
            expiry = _utc(scope.valid_until) if scope.valid_until is not None else None
        except OverflowError as exc:
            raise ProcessingAuthorizationError(422, "INVALID_REQUEST") from exc
        if expiry is not None and expiry <= now:
            raise ProcessingAuthorizationError(422, "INVALID_REQUEST")
        _revoke(connection, video_id, actor_id, now)
        row = connection.execute(
            _TABLE.insert().values(
                **scope.model_dump(mode="json", exclude={"valid_until"}), valid_until=expiry,
                authorization_id=uuid4(), video_id=video_id, confirmed_by=actor_id, confirmed_at=now,
            ).returning(*_TABLE.c)
        ).mappings().one()
        return AuthorizationRecord.model_validate(row)


def revoke_authorization(engine: Engine, course_id: UUID, video_id: UUID, actor_id: UUID) -> None:
    with engine.begin() as connection:
        _require_video(connection, course_id, video_id, lock=True)
        _revoke(connection, video_id, actor_id, datetime.now(UTC))


def _require_scope(row: RowMapping | None, services: set[Service], purpose: ProcessingPurpose) -> UUID:
    if row is None:
        raise ProcessingAuthorizationError(409, "AUTHORIZATION_MISSING")
    if _is_expired(row, datetime.now(UTC)):
        raise ProcessingAuthorizationError(409, "AUTHORIZATION_EXPIRED")
    categories = {_PROVIDER_DATA[service] for service in services}
    recipients = row["recipients"]
    if (
        row["purpose"] != purpose.value
        or (purpose is ProcessingPurpose.SUBTITLE_GENERATION and "llm" in services)
        or not services.issubset(row["services"])
        or not categories.issubset(row["data_categories"])
        or not isinstance(recipients, Mapping)
        or any(recipients.get(service) not in _ALLOWED_RECIPIENTS[service] for service in services)
    ):
        raise ProcessingAuthorizationError(409, "AUTHORIZATION_SCOPE_INSUFFICIENT")
    return row["authorization_id"]


def recipients_for(connection: Connection, video_id: UUID, authorization_id: UUID) -> Mapping[str, str] | None:
    """只读查询已受理任务原授权确认的接收平台。未撤销、未过期且属于该视频时返回映射，否则返回 None。"""
    row = connection.execute(
        sa.select(_TABLE).where(_unrevoked(video_id), _COLUMNS.authorization_id == authorization_id),
    ).mappings().one_or_none()
    if row is None or _is_expired(row, datetime.now(UTC)):
        return None
    recipients = row["recipients"]
    if not isinstance(recipients, Mapping):
        return None
    confirmed = {
        service: recipient
        for service, recipient in recipients.items()
        if service in row["services"] and isinstance(recipient, str) and recipient
    }
    return confirmed or None


def require_generation_authorization(connection: Connection, course_id: UUID, video_id: UUID) -> UUID:
    """首次生成及重试共用。调用者须验权，并在同一事务记录返回的授权 ID。"""
    _require_video(connection, course_id, video_id, lock=True)
    row = connection.execute(sa.select(_TABLE).where(_unrevoked(video_id))).mappings().one_or_none()
    return _require_scope(row, {"asr", "llm"}, ProcessingPurpose.SUBTITLE_AND_CHAPTER_GENERATION)


def require_bound_authorization(
    connection: Connection, video_id: UUID, authorization_id: UUID, services: set[Service],
    *, purpose: ProcessingPurpose = ProcessingPurpose.SUBTITLE_AND_CHAPTER_GENERATION,
) -> None:
    """只读核对已受理任务绑定的授权，续签后的新授权不能替代它。"""
    row = connection.execute(
        sa.select(_TABLE).where(_unrevoked(video_id), _COLUMNS.authorization_id == authorization_id),
    ).mappings().one_or_none()
    _require_scope(row, services, purpose)


def require_provider_authorization(
    engine: Engine, video_id: UUID, authorization_id: UUID, service: Service,
    *, purpose: ProcessingPurpose = ProcessingPurpose.SUBTITLE_AND_CHAPTER_GENERATION,
) -> None:
    """每次外发前重新查询任务受理时的授权。续签不恢复已经失效的旧任务授权。"""
    with engine.connect() as connection:
        require_bound_authorization(connection, video_id, authorization_id, {service}, purpose=purpose)
