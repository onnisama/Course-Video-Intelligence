"""章节修订、批量确认、提交审核、教师发布与审核读稿服务（#17、#18）。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
import logging
import math
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat, field_validator, model_validator
import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine, RowMapping

from app import auth, courses, models, permissions
from app.courses import PermissionDenied

logger = logging.getLogger(__name__)

CHAPTER_TITLE_MAX_LENGTH = 200
CHAPTER_SUMMARY_MAX_LENGTH = 2000
MAX_CONFIRM_TARGETS = 200
REVIEW_HISTORY_LIMIT = 20

TargetType = Literal["subtitle_segment", "chapter"]
ConfirmationStatus = Literal["pending", "confirmed"]
RevisionAction = Literal["edit", "confirm", "publish"]
RevisionTargetType = Literal["subtitle_segment", "chapter", "video"]
ReviewErrorCode = Literal[
    "AUTH_REQUIRED",
    "ORIGIN_FORBIDDEN",
    "FORBIDDEN",
    "VIDEO_NOT_FOUND",
    "CHAPTER_NOT_FOUND",
    "TARGET_NOT_FOUND",
    "CONTENT_NOT_READY",
    "ACCESS_SUSPENSION_NOT_ACKNOWLEDGED",
    "CONTENT_CONFLICT",
    "CONTENT_NOT_CONFIRMED",
    "VIDEO_ALREADY_PUBLISHED",
    "INVALID_REQUEST",
    "VIDEO_SERVICE_UNAVAILABLE",
]

_VIDEOS = models.videos
_TASKS = models.generation_tasks
_SEGMENTS = models.subtitle_segments
_CHAPTERS = models.chapters
_SUBMISSIONS = models.review_submissions
_LOGS = models.revision_logs
_USERS = models.users


class ReviewError(Exception):
    """审核与发布领域的结构化业务异常。"""

    def __init__(self, status_code: int, code: str, **details: Any) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.detail: dict[str, Any] = {"code": code, **details}


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _iso_utc(value: datetime | None) -> str | None:
    return _utc(value).isoformat().replace("+00:00", "Z") if value is not None else None


def _as_decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return Decimal(0) if value == 0 else value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        result = Decimal(str(value))
        return Decimal(0) if result == 0 else result
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        return None
    return Decimal(0) if result == 0 else result


def _as_json_float(value: Decimal) -> float | None:
    if not value.is_finite():
        return None
    try:
        projected = float(value)
    except OverflowError:
        return None
    if not math.isfinite(projected):
        return None
    return 0.0 if projected == 0 else projected


def _valid_duration(value: object) -> Decimal | None:
    duration = _as_decimal(value)
    if duration is None or not duration.is_finite() or duration <= 0:
        return None
    projected = _as_json_float(duration)
    if projected is None or projected <= 0:
        return None
    return duration


def _is_valid_utf8(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _clean_text(value: str, *, max_length: int) -> str:
    if "\x00" in value or not _is_valid_utf8(value):
        raise ValueError("文本不能包含空字符或无效代理项。")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_length:
        raise ValueError("文本长度超出允许范围。")
    return cleaned


def _valid_stored_text(value: object, *, max_length: int | None = None) -> bool:
    if not isinstance(value, str) or "\x00" in value or not _is_valid_utf8(value):
        return False
    cleaned = value.strip()
    if not cleaned:
        return False
    return max_length is None or len(cleaned) <= max_length


def _conflict_range_floats(start_raw: object, end_raw: object) -> tuple[float, float] | None:
    """校验冲突展示用时间范围：要求原始 Decimal 非负且 start < end，且两端无溢出或非零下溢归零。"""
    start = _as_decimal(start_raw)
    end = _as_decimal(end_raw)
    if start is None or end is None or not start.is_finite() or not end.is_finite():
        return None
    if not Decimal(0) <= start < end:
        return None
    start_f = _as_json_float(start)
    end_f = _as_json_float(end)
    if start_f is None or end_f is None:
        return None
    if (start != 0 and start_f == 0.0) or (end != 0 and end_f == 0.0):
        return None
    if not 0.0 <= start_f < end_f:
        return None
    return start_f, end_f


def _validated_range_floats(start_raw: object, end_raw: object, duration: Decimal) -> tuple[float, float] | None:
    bounds = _conflict_range_floats(start_raw, end_raw)
    if bounds is None:
        return None
    end = _as_decimal(end_raw)
    duration_f = _as_json_float(duration)
    if end is None or duration_f is None or not end <= duration or not bounds[1] <= duration_f:
        return None
    return bounds


def _valid_stored_range(start_raw: object, end_raw: object, duration: Decimal) -> bool:
    return _validated_range_floats(start_raw, end_raw, duration) is not None


class ChapterEditInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_version: Annotated[int, Field(ge=1)]
    title: str | None = None
    summary: str | None = None
    start_seconds: FiniteFloat | None = None
    end_seconds: FiniteFloat | None = None
    acknowledge_access_suspension: bool = False

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("章节标题不能为空。")
        return _clean_text(value, max_length=CHAPTER_TITLE_MAX_LENGTH)

    @field_validator("summary")
    @classmethod
    def validate_summary(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("章节摘要不能为空。")
        return _clean_text(value, max_length=CHAPTER_SUMMARY_MAX_LENGTH)

    @model_validator(mode="after")
    def validate_changes(self) -> "ChapterEditInput":
        time_fields = {"start_seconds", "end_seconds"} & self.model_fields_set
        if time_fields:
            if self.start_seconds is None or self.end_seconds is None:
                raise ValueError("修改时间时须同时提供起止时间。")
            if not 0 <= self.start_seconds < self.end_seconds:
                raise ValueError("开始时间须非负且早于结束时间。")
        elif self.title is None and self.summary is None:
            raise ValueError("至少提供一项修改内容。")
        return self


class ConfirmTargetInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    expected_version: Annotated[int, Field(ge=1)]

    @field_validator("id", mode="before")
    @classmethod
    def parse_uuid(cls, value: object) -> object:
        if isinstance(value, str):
            return UUID(value)
        return value


class ReviewConfirmInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    target_type: TargetType
    targets: list[ConfirmTargetInput] | None = None
    confirm_all: bool | None = None
    expected_content_version: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def validate_mode(self) -> "ReviewConfirmInput":
        fields = self.model_fields_set
        has_targets = "targets" in fields
        has_confirm_all = "confirm_all" in fields
        has_content_version = "expected_content_version" in fields

        if has_targets:
            if has_confirm_all or has_content_version or self.targets is None:
                raise ValueError("targets 与 confirm_all 不能同时提供。")
            if not 1 <= len(self.targets) <= MAX_CONFIRM_TARGETS:
                raise ValueError("勾选确认条数须在 1 到 200 之间。")
            if len({item.id for item in self.targets}) != len(self.targets):
                raise ValueError("勾选列表包含重复目标 ID。")
            return self

        if has_confirm_all and self.confirm_all is True and has_content_version and self.expected_content_version is not None:
            return self

        raise ValueError("须在 targets 与 confirm_all + expected_content_version 之间二选一。")


class UnconfirmedCounts(BaseModel):
    subtitle_segment: int
    chapter: int


class ReviewSubtitle(BaseModel):
    segment_id: UUID
    sequence_no: int
    text: str
    start_seconds: float
    end_seconds: float
    confirmation: ConfirmationStatus
    version: int
    updated_at: AwareDatetime

    @field_validator("updated_at", mode="before")
    @classmethod
    def normalize_updated_at(cls, value: datetime) -> datetime:
        return _utc(value)


class ReviewChapter(BaseModel):
    chapter_id: UUID
    sequence_no: int
    title: str
    summary: str
    start_seconds: float
    end_seconds: float
    confirmation: ConfirmationStatus
    version: int
    updated_at: AwareDatetime

    @field_validator("updated_at", mode="before")
    @classmethod
    def normalize_updated_at(cls, value: datetime) -> datetime:
        return _utc(value)


class ReviewVideoSummary(BaseModel):
    video_id: UUID
    title: str
    duration_seconds: float
    video_status: Literal["pending_review", "published"]
    content_version: int
    published_at: AwareDatetime | None

    @field_validator("published_at", mode="before")
    @classmethod
    def normalize_published_at(cls, value: datetime | None) -> datetime | None:
        return _utc(value) if value is not None else None


class ReviewGenerationSummary(BaseModel):
    attempt_no: int
    progress: Literal["processing", "succeeded", "failed"]
    failure_reason: str | None
    finished_at: AwareDatetime | None

    @field_validator("finished_at", mode="before")
    @classmethod
    def normalize_finished_at(cls, value: datetime | None) -> datetime | None:
        return _utc(value) if value is not None else None


class ReviewSubtitlePage(BaseModel):
    items: list[ReviewSubtitle]
    page: int
    page_size: int
    total: int


class ReviewChapterPage(BaseModel):
    items: list[ReviewChapter]
    page: int
    page_size: int
    total: int


class ReviewLastSubmission(BaseModel):
    submission_id: UUID
    submitted_by: UUID
    submitted_at: AwareDatetime

    @field_validator("submitted_at", mode="before")
    @classmethod
    def normalize_submitted_at(cls, value: datetime) -> datetime:
        return _utc(value)


class ReviewRevisionSummary(BaseModel):
    revision_id: UUID
    action: RevisionAction
    target_type: RevisionTargetType
    target_id: UUID
    operator: str
    operated_at: AwareDatetime

    @field_validator("operated_at", mode="before")
    @classmethod
    def normalize_operated_at(cls, value: datetime) -> datetime:
        return _utc(value)


class ReviewPageResponse(BaseModel):
    video: ReviewVideoSummary
    generation: ReviewGenerationSummary | None
    unconfirmed: UnconfirmedCounts
    subtitle_segments: ReviewSubtitlePage
    chapters: ReviewChapterPage
    last_submission: ReviewLastSubmission | None
    revisions: list[ReviewRevisionSummary]


class ChapterSavedResponse(BaseModel):
    chapter: ReviewChapter
    video_status: Literal["pending_review"]
    content_version: int
    access_suspended: bool
    unconfirmed: UnconfirmedCounts


class ReviewConfirmResponse(BaseModel):
    confirmed_count: int
    unconfirmed: UnconfirmedCounts


class ReviewSubmissionResponse(BaseModel):
    submission_id: UUID
    video_id: UUID
    submitted_by: UUID
    submitted_at: AwareDatetime
    unconfirmed: UnconfirmedCounts

    @field_validator("submitted_at", mode="before")
    @classmethod
    def normalize_submitted_at(cls, value: datetime) -> datetime:
        return _utc(value)


class ConfirmConflictItem(BaseModel):
    id: UUID
    current_version: int


class ReviewErrorDetail(BaseModel):
    code: ReviewErrorCode
    current: ReviewChapter | None = None
    conflicts: list[ConfirmConflictItem] | None = None
    current_content_version: int | None = None
    unconfirmed: UnconfirmedCounts | None = None
    video_duration_seconds: float | None = None


class ReviewErrorResponse(BaseModel):
    detail: ReviewErrorDetail


class VideoPublicationResponse(BaseModel):
    video_id: UUID
    video_status: Literal["published"]
    published_at: AwareDatetime

    @field_validator("published_at", mode="before")
    @classmethod
    def normalize_published_at(cls, value: datetime) -> datetime:
        return _utc(value)


def require_review_permission(
    engine: Engine,
    identity: auth.UserIdentity,
    course_id: UUID,
    action: permissions.CourseAction,
    *,
    video_id: UUID | None = None,
    target_id: UUID | None = None,
) -> courses.CourseRole:
    """校验审核或发布权限；越权时仅记录脱敏标识，不输出内容或时间戳。"""
    try:
        return permissions.require_course_permission(engine, identity, course_id, action)
    except PermissionDenied:
        logger.warning(
            "review_access_forbidden action=%s user_id=%s course_id=%s video_id=%s target_id=%s",
            action.value, identity.id, course_id, video_id, target_id,
        )
        raise


def _lock_video(connection: Connection, course_id: UUID, video_id: UUID) -> RowMapping:
    row = connection.execute(
        sa.select(_VIDEOS)
        .where(_VIDEOS.c.course_id == course_id, _VIDEOS.c.video_id == video_id)
        .with_for_update()
    ).mappings().one_or_none()
    if row is None:
        raise ReviewError(404, "VIDEO_NOT_FOUND")
    return row


def _pending_count(connection: Connection, table: sa.Table, video_id: UUID) -> int:
    return int(
        connection.scalar(
            sa.select(sa.func.count())
            .select_from(table)
            .where(table.c.video_id == video_id, table.c.confirmation == "pending")
        )
        or 0
    )


def _unconfirmed_counts(connection: Connection, video_id: UUID) -> UnconfirmedCounts:
    return UnconfirmedCounts(
        subtitle_segment=_pending_count(connection, _SEGMENTS, video_id),
        chapter=_pending_count(connection, _CHAPTERS, video_id),
    )


def _recent_revisions(connection: Connection, video_id: UUID) -> list[ReviewRevisionSummary]:
    video_logs = (
        sa.select(
            _LOGS.c.revision_id,
            _LOGS.c.action,
            sa.literal("video").label("target_type"),
            _LOGS.c.video_id.label("target_id"),
            _USERS.c.username.label("operator"),
            _LOGS.c.operated_at,
        )
        .select_from(_LOGS.join(_USERS, _USERS.c.id == _LOGS.c.operator_id))
        .where(_LOGS.c.video_id == video_id)
    )
    segment_logs = (
        sa.select(
            _LOGS.c.revision_id,
            _LOGS.c.action,
            sa.literal("subtitle_segment").label("target_type"),
            _LOGS.c.segment_id.label("target_id"),
            _USERS.c.username.label("operator"),
            _LOGS.c.operated_at,
        )
        .select_from(
            _LOGS.join(_SEGMENTS, _SEGMENTS.c.segment_id == _LOGS.c.segment_id).join(
                _USERS, _USERS.c.id == _LOGS.c.operator_id
            )
        )
        .where(_SEGMENTS.c.video_id == video_id)
    )
    chapter_logs = (
        sa.select(
            _LOGS.c.revision_id,
            _LOGS.c.action,
            sa.literal("chapter").label("target_type"),
            _LOGS.c.chapter_id.label("target_id"),
            _USERS.c.username.label("operator"),
            _LOGS.c.operated_at,
        )
        .select_from(
            _LOGS.join(_CHAPTERS, _CHAPTERS.c.chapter_id == _LOGS.c.chapter_id).join(
                _USERS, _USERS.c.id == _LOGS.c.operator_id
            )
        )
        .where(_CHAPTERS.c.video_id == video_id)
    )
    combined = sa.union_all(video_logs, segment_logs, chapter_logs).subquery()
    rows = connection.execute(
        sa.select(combined)
        .order_by(combined.c.operated_at.desc(), combined.c.revision_id.desc())
        .limit(REVIEW_HISTORY_LIMIT)
    ).mappings().all()
    return [ReviewRevisionSummary.model_validate(row) for row in rows]


def _row_content_valid(row: RowMapping, *, is_segment: bool, duration: Decimal) -> bool:
    if not _valid_stored_range(row["start_seconds"], row["end_seconds"], duration):
        return False
    if is_segment:
        return _valid_stored_text(row["text"])
    return (
        _valid_stored_text(row["title"], max_length=CHAPTER_TITLE_MAX_LENGTH)
        and _valid_stored_text(row["summary"], max_length=CHAPTER_SUMMARY_MAX_LENGTH)
    )


def _serialize_segment(row: RowMapping, duration: Decimal) -> ReviewSubtitle:
    bounds = _validated_range_floats(row["start_seconds"], row["end_seconds"], duration)
    if bounds is None or not _valid_stored_text(row["text"]):
        raise ReviewError(409, "CONTENT_NOT_READY")
    start_f, end_f = bounds
    return ReviewSubtitle(
        segment_id=row["segment_id"],
        sequence_no=row["sequence_no"],
        text=row["text"],
        start_seconds=start_f,
        end_seconds=end_f,
        confirmation=row["confirmation"],
        version=row["version"],
        updated_at=row["updated_at"],
    )


def _serialize_chapter(row: RowMapping, duration: Decimal) -> ReviewChapter:
    bounds = _validated_range_floats(row["start_seconds"], row["end_seconds"], duration)
    if (
        bounds is None
        or not _valid_stored_text(row["title"], max_length=CHAPTER_TITLE_MAX_LENGTH)
        or not _valid_stored_text(row["summary"], max_length=CHAPTER_SUMMARY_MAX_LENGTH)
    ):
        raise ReviewError(409, "CONTENT_NOT_READY")
    start_f, end_f = bounds
    return ReviewChapter(
        chapter_id=row["chapter_id"],
        sequence_no=row["sequence_no"],
        title=row["title"],
        summary=row["summary"],
        start_seconds=start_f,
        end_seconds=end_f,
        confirmation=row["confirmation"],
        version=row["version"],
        updated_at=row["updated_at"],
    )


def _exact_decimal_str(dec: Decimal) -> str:
    try:
        normalized = dec.normalize()
    except InvalidOperation:
        return str(dec)
    return str(normalized) if normalized == dec else str(dec)


def _stored_time_for_log(raw: object) -> float | str:
    dec = _as_decimal(raw)
    if dec is None or not dec.is_finite():
        return str(raw)
    projected = _as_json_float(dec)
    if projected is None or (dec != 0 and projected == 0.0):
        return _exact_decimal_str(dec)
    return projected


def _serialize_chapter_conflict(row: RowMapping) -> dict[str, Any]:
    """序列化冲突时的当前章节；允许旧时间超视频时长或空白文本，但拒绝非 UTF-8/NUL 或非有限浮点。"""
    title = row["title"]
    summary = row["summary"]
    if (
        not isinstance(title, str)
        or "\x00" in title
        or not _is_valid_utf8(title)
        or not isinstance(summary, str)
        or "\x00" in summary
        or not _is_valid_utf8(summary)
    ):
        raise ReviewError(409, "CONTENT_NOT_READY")
    bounds = _conflict_range_floats(row["start_seconds"], row["end_seconds"])
    if bounds is None:
        raise ReviewError(409, "CONTENT_NOT_READY")
    start_f, end_f = bounds
    return ReviewChapter(
        chapter_id=row["chapter_id"],
        sequence_no=row["sequence_no"],
        title=title,
        summary=summary,
        start_seconds=start_f,
        end_seconds=end_f,
        confirmation=row["confirmation"],
        version=row["version"],
        updated_at=row["updated_at"],
    ).model_dump(mode="json")


def compute_time_range_delta(
    row: RowMapping,
    start_dec: Decimal,
    end_dec: Decimal,
    new_bounds: tuple[float, float],
    duration: Decimal,
) -> tuple[dict[str, Decimal], dict[str, float | str], dict[str, float]]:
    """计算时间字段更新量与无损留痕差量。"""
    db_updates: dict[str, Decimal] = {}
    old_delta: dict[str, float | str] = {}
    new_delta: dict[str, float] = {}
    new_start_f, new_end_f = new_bounds
    old_range_valid = _valid_stored_range(row["start_seconds"], row["end_seconds"], duration)
    for field_name, raw_old, new_dec, new_f in (
        ("start_seconds", row["start_seconds"], start_dec, new_start_f),
        ("end_seconds", row["end_seconds"], end_dec, new_end_f),
    ):
        old_dec = _as_decimal(raw_old)
        old_log_val = _stored_time_for_log(raw_old)
        if not old_range_valid and old_dec is not None and isinstance(old_log_val, float):
            if _as_decimal(old_log_val) != old_dec:
                old_log_val = _exact_decimal_str(old_dec)
        if new_f != old_log_val:
            db_updates[field_name] = new_dec
            old_delta[field_name] = old_log_val
            new_delta[field_name] = new_f
        elif not old_range_valid and (old_dec is None or old_dec != new_dec):
            db_updates[field_name] = new_dec
            old_delta[field_name] = _exact_decimal_str(old_dec) if old_dec is not None else str(raw_old)
            new_delta[field_name] = new_f
    return db_updates, old_delta, new_delta


def check_consistent_batch(
    connection: Connection,
    video_id: UUID,
    *,
    tasks: sa.Table = _TASKS,
    segments: sa.Table = _SEGMENTS,
    chapters: sa.Table = _CHAPTERS,
) -> tuple[RowMapping, int, int] | None:
    """校验最新生成尝试已成功、无旧批次残留混批，且字幕与章节均非空；不满足时返回 None。"""
    task_cols = [tasks.c.task_id, tasks.c.attempt_no, tasks.c.progress]
    for optional_name in ("failure_reason", "finished_at"):
        col = tasks.c.get(optional_name)
        if col is not None:
            task_cols.append(col)
    latest_task = connection.execute(
        sa.select(*task_cols)
        .where(tasks.c.video_id == video_id)
        .order_by(tasks.c.attempt_no.desc())
        .limit(1)
    ).mappings().one_or_none()
    if latest_task is None or latest_task["progress"] != "succeeded":
        return None

    latest_task_id = latest_task["task_id"]
    other_segments = int(
        connection.scalar(
            sa.select(sa.func.count())
            .select_from(segments)
            .where(
                segments.c.video_id == video_id,
                sa.or_(segments.c.generation_task_id != latest_task_id, segments.c.generation_task_id.is_(None)),
            )
        )
        or 0
    )
    other_chapters = int(
        connection.scalar(
            sa.select(sa.func.count())
            .select_from(chapters)
            .where(
                chapters.c.video_id == video_id,
                sa.or_(chapters.c.generation_task_id != latest_task_id, chapters.c.generation_task_id.is_(None)),
            )
        )
        or 0
    )
    if other_segments > 0 or other_chapters > 0:
        return None

    seg_total = int(
        connection.scalar(
            sa.select(sa.func.count())
            .select_from(segments)
            .where(segments.c.video_id == video_id, segments.c.generation_task_id == latest_task_id)
        )
        or 0
    )
    chap_total = int(
        connection.scalar(
            sa.select(sa.func.count())
            .select_from(chapters)
            .where(chapters.c.video_id == video_id, chapters.c.generation_task_id == latest_task_id)
        )
        or 0
    )
    if seg_total == 0 or chap_total == 0:
        return None

    return latest_task, seg_total, chap_total


def _require_consistent_batch(connection: Connection, video_id: UUID) -> tuple[RowMapping, int, int]:
    """校验最新生成尝试已成功、无旧批次残留混批，且字幕与章节均非空。"""
    result = check_consistent_batch(connection, video_id)
    if result is None:
        raise ReviewError(409, "CONTENT_NOT_READY")
    return result


def _require_ready_batch(connection: Connection, video_id: UUID, duration: Decimal) -> UUID:
    """校验最新生成批次结构完整且全部字幕与章节的文本与时间范围均合规。"""
    latest_task, _seg_total, _chap_total = _require_consistent_batch(connection, video_id)
    latest_task_id = latest_task["task_id"]

    seg_rows = connection.execute(
        sa.select(_SEGMENTS.c.text, _SEGMENTS.c.start_seconds, _SEGMENTS.c.end_seconds).where(
            _SEGMENTS.c.video_id == video_id,
            _SEGMENTS.c.generation_task_id == latest_task_id,
        )
    ).mappings().all()
    chap_rows = connection.execute(
        sa.select(
            _CHAPTERS.c.title, _CHAPTERS.c.summary, _CHAPTERS.c.start_seconds, _CHAPTERS.c.end_seconds,
        ).where(
            _CHAPTERS.c.video_id == video_id,
            _CHAPTERS.c.generation_task_id == latest_task_id,
        )
    ).mappings().all()

    if any(not _row_content_valid(row, is_segment=True, duration=duration) for row in seg_rows) or any(
        not _row_content_valid(row, is_segment=False, duration=duration) for row in chap_rows
    ):
        raise ReviewError(409, "CONTENT_NOT_READY")

    return latest_task_id


def get_video_review(
    engine: Engine,
    course_id: UUID,
    video_id: UUID,
    *,
    segment_page: int = 1,
    chapter_page: int = 1,
    page_size: int = 50,
) -> ReviewPageResponse:
    """读取待审核或已发布视频的审核稿、实时未确认数、最近提交与修订摘要。"""
    conn_ctx = (
        engine.connect().execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
        if engine.dialect.name == "postgresql"
        else engine.connect()
    )
    with conn_ctx as connection:
        video = connection.execute(
            sa.select(
                _VIDEOS.c.video_id,
                _VIDEOS.c.title,
                _VIDEOS.c.duration_seconds,
                _VIDEOS.c.video_status,
                _VIDEOS.c.content_version,
                _VIDEOS.c.published_at,
            ).where(_VIDEOS.c.course_id == course_id, _VIDEOS.c.video_id == video_id)
        ).mappings().one_or_none()
        if video is None:
            raise ReviewError(404, "VIDEO_NOT_FOUND")
        duration = _valid_duration(video["duration_seconds"])
        if video["video_status"] not in ("pending_review", "published") or duration is None:
            raise ReviewError(409, "CONTENT_NOT_READY")

        latest_task, seg_total, chap_total = _require_consistent_batch(connection, video_id)

        seg_offset = (segment_page - 1) * page_size
        if seg_offset < seg_total:
            seg_rows = connection.execute(
                sa.select(_SEGMENTS)
                .where(_SEGMENTS.c.video_id == video_id)
                .order_by(_SEGMENTS.c.start_seconds.asc(), _SEGMENTS.c.sequence_no.asc(), _SEGMENTS.c.segment_id.asc())
                .offset(seg_offset)
                .limit(page_size)
            ).mappings().all()
        else:
            seg_rows = []

        chap_offset = (chapter_page - 1) * page_size
        if chap_offset < chap_total:
            chap_rows = connection.execute(
                sa.select(_CHAPTERS)
                .where(_CHAPTERS.c.video_id == video_id)
                .order_by(_CHAPTERS.c.start_seconds.asc(), _CHAPTERS.c.sequence_no.asc(), _CHAPTERS.c.chapter_id.asc())
                .offset(chap_offset)
                .limit(page_size)
            ).mappings().all()
        else:
            chap_rows = []

        last_sub = connection.execute(
            sa.select(
                _SUBMISSIONS.c.submission_id,
                _SUBMISSIONS.c.submitted_by,
                _SUBMISSIONS.c.submitted_at,
            )
            .where(_SUBMISSIONS.c.video_id == video_id)
            .order_by(_SUBMISSIONS.c.submitted_at.desc(), _SUBMISSIONS.c.submission_id.desc())
            .limit(1)
        ).mappings().one_or_none()

        unconfirmed = _unconfirmed_counts(connection, video_id)
        revisions = _recent_revisions(connection, video_id)

    return ReviewPageResponse(
        video=ReviewVideoSummary(
            video_id=video["video_id"],
            title=video["title"],
            duration_seconds=float(duration),
            video_status=video["video_status"],
            content_version=video["content_version"],
            published_at=video["published_at"],
        ),
        generation=ReviewGenerationSummary.model_validate(latest_task),
        unconfirmed=unconfirmed,
        subtitle_segments=ReviewSubtitlePage(
            items=[_serialize_segment(row, duration) for row in seg_rows],
            page=segment_page,
            page_size=page_size,
            total=seg_total,
        ),
        chapters=ReviewChapterPage(
            items=[_serialize_chapter(row, duration) for row in chap_rows],
            page=chapter_page,
            page_size=page_size,
            total=chap_total,
        ),
        last_submission=ReviewLastSubmission.model_validate(last_sub) if last_sub is not None else None,
        revisions=revisions,
    )


def edit_chapter(
    engine: Engine,
    course_id: UUID,
    video_id: UUID,
    chapter_id: UUID,
    operator_id: UUID,
    edit: ChapterEditInput,
) -> ChapterSavedResponse:
    """修订章节标题、摘要或时间范围；按统一锁序校验并写入差量留痕。"""
    with engine.begin() as connection:
        video = _lock_video(connection, course_id, video_id)
        duration = _valid_duration(video["duration_seconds"])
        if video["video_status"] not in ("pending_review", "published") or duration is None:
            raise ReviewError(409, "CONTENT_NOT_READY")
        _require_consistent_batch(connection, video_id)

        target = sa.and_(_CHAPTERS.c.video_id == video_id, _CHAPTERS.c.chapter_id == chapter_id)
        row = connection.execute(sa.select(_CHAPTERS).where(target).with_for_update()).mappings().one_or_none()
        if row is None:
            raise ReviewError(404, "CHAPTER_NOT_FOUND")

        start_dec: Decimal | None = None
        end_dec: Decimal | None = None
        new_bounds: tuple[float, float] | None = None
        if edit.start_seconds is not None and edit.end_seconds is not None:
            start_dec = _as_decimal(edit.start_seconds)
            end_dec = _as_decimal(edit.end_seconds)
            new_bounds = _validated_range_floats(start_dec, end_dec, duration)
            if start_dec is None or end_dec is None or new_bounds is None:
                raise ReviewError(422, "INVALID_REQUEST", video_duration_seconds=float(duration))

        suspended = video["video_status"] == "published"
        if suspended and not edit.acknowledge_access_suspension:
            raise ReviewError(409, "ACCESS_SUSPENSION_NOT_ACKNOWLEDGED")

        if row["version"] != edit.expected_version:
            raise ReviewError(409, "CONTENT_CONFLICT", current=_serialize_chapter_conflict(row))

        # 校验更新后的最终文本与时间范围，允许用合法新值修复损坏旧值，拒绝未修复的写请求带出非法数据
        effective_title = edit.title if edit.title is not None else row["title"]
        effective_summary = edit.summary if edit.summary is not None else row["summary"]
        effective_start = start_dec if start_dec is not None else row["start_seconds"]
        effective_end = end_dec if end_dec is not None else row["end_seconds"]
        if (
            not _valid_stored_text(effective_title, max_length=CHAPTER_TITLE_MAX_LENGTH)
            or not _valid_stored_text(effective_summary, max_length=CHAPTER_SUMMARY_MAX_LENGTH)
            or not _valid_stored_range(effective_start, effective_end, duration)
        ):
            raise ReviewError(409, "CONTENT_NOT_READY")

        db_updates: dict[str, Any] = {}
        old_delta: dict[str, Any] = {}
        new_delta: dict[str, Any] = {}

        if edit.title is not None and edit.title != row["title"]:
            db_updates["title"] = edit.title
            old_delta["title"] = row["title"]
            new_delta["title"] = edit.title
        if edit.summary is not None and edit.summary != row["summary"]:
            db_updates["summary"] = edit.summary
            old_delta["summary"] = row["summary"]
            new_delta["summary"] = edit.summary
        if start_dec is not None and end_dec is not None and new_bounds is not None:
            time_updates, time_old, time_new = compute_time_range_delta(
                row, start_dec, end_dec, new_bounds, duration,
            )
            db_updates.update(time_updates)
            old_delta.update(time_old)
            new_delta.update(time_new)

        if not db_updates:
            raise ReviewError(422, "INVALID_REQUEST")

        now = datetime.now(UTC)
        updated = connection.execute(
            _CHAPTERS.update()
            .where(target, _CHAPTERS.c.version == edit.expected_version)
            .values(
                **db_updates,
                confirmation="pending",
                version=_CHAPTERS.c.version + 1,
                updated_at=now,
            )
            .returning(*_CHAPTERS.c)
        ).mappings().one_or_none()
        if updated is None:
            latest = connection.execute(sa.select(_CHAPTERS).where(target)).mappings().one_or_none()
            if latest is None:
                raise ReviewError(404, "CHAPTER_NOT_FOUND")
            raise ReviewError(
                409,
                "CONTENT_CONFLICT",
                current=_serialize_chapter_conflict(latest),
            )

        after = _serialize_chapter(updated, duration)
        new_content_version = connection.execute(
            _VIDEOS.update()
            .where(_VIDEOS.c.video_id == video_id)
            .values(video_status="pending_review", content_version=_VIDEOS.c.content_version + 1)
            .returning(_VIDEOS.c.content_version)
        ).scalar_one()

        old_delta["version"] = row["version"]
        new_delta["version"] = after.version
        if row["confirmation"] != "pending":
            old_delta["confirmation"] = row["confirmation"]
            new_delta["confirmation"] = "pending"

        connection.execute(
            _LOGS.insert().values(
                revision_id=uuid4(),
                chapter_id=chapter_id,
                action="edit",
                operator_id=operator_id,
                old_value=old_delta,
                new_value=new_delta,
                operated_at=now,
            )
        )
        return ChapterSavedResponse(
            chapter=after,
            video_status="pending_review",
            content_version=new_content_version,
            access_suspended=suspended,
            unconfirmed=_unconfirmed_counts(connection, video_id),
        )


def confirm_review_items(
    engine: Engine,
    course_id: UUID,
    video_id: UUID,
    operator_id: UUID,
    request: ReviewConfirmInput,
) -> ReviewConfirmResponse:
    """单项、勾选或按类型全部确认字幕片段或章节，并记录确认留痕。"""
    with engine.begin() as connection:
        video = _lock_video(connection, course_id, video_id)
        if video["video_status"] == "published":
            raise ReviewError(409, "VIDEO_ALREADY_PUBLISHED")
        duration = _valid_duration(video["duration_seconds"])
        if video["video_status"] != "pending_review" or duration is None:
            raise ReviewError(409, "CONTENT_NOT_READY")
        latest_task, _seg_total, _chap_total = _require_consistent_batch(connection, video_id)

        is_segment = request.target_type == "subtitle_segment"
        table = _SEGMENTS if is_segment else _CHAPTERS
        pk_col = table.c.segment_id if is_segment else table.c.chapter_id
        content_cols = (
            (table.c.text, table.c.start_seconds, table.c.end_seconds)
            if is_segment
            else (table.c.title, table.c.summary, table.c.start_seconds, table.c.end_seconds)
        )
        log_fk_name = "segment_id" if is_segment else "chapter_id"
        now = datetime.now(UTC)

        if request.targets is not None:
            sorted_targets = sorted(request.targets, key=lambda item: item.id)
            target_ids = [item.id for item in sorted_targets]
            rows = connection.execute(
                sa.select(pk_col, table.c.version, table.c.confirmation, *content_cols)
                .where(table.c.video_id == video_id, pk_col.in_(target_ids))
                .order_by(pk_col.asc())
                .with_for_update()
            ).mappings().all()
            if len(rows) != len(sorted_targets):
                raise ReviewError(404, "TARGET_NOT_FOUND")

            row_map = {row[pk_col.name]: row for row in rows}
            conflicts = [
                {"id": str(item.id), "current_version": row_map[item.id]["version"]}
                for item in sorted_targets
                if row_map[item.id]["version"] != item.expected_version
            ]
            if conflicts:
                raise ReviewError(409, "CONTENT_CONFLICT", conflicts=conflicts)
            if any(not _row_content_valid(row, is_segment=is_segment, duration=duration) for row in rows):
                raise ReviewError(409, "CONTENT_NOT_READY")

            pending_ids = [item.id for item in sorted_targets if row_map[item.id]["confirmation"] == "pending"]
            if pending_ids:
                connection.execute(
                    table.update()
                    .where(table.c.video_id == video_id, pk_col.in_(pending_ids), table.c.confirmation == "pending")
                    .values(confirmation="confirmed")
                )
                connection.execute(
                    _LOGS.insert(),
                    [
                        {
                            "revision_id": uuid4(),
                            log_fk_name: item_id,
                            "action": "confirm",
                            "operator_id": operator_id,
                            "old_value": {"confirmation": "pending"},
                            "new_value": {"confirmation": "confirmed"},
                            "operated_at": now - timedelta(microseconds=len(pending_ids) - 1 - index),
                        }
                        for index, item_id in enumerate(pending_ids)
                    ],
                )
            confirmed_count = len(pending_ids)
        else:
            all_rows = connection.execute(
                sa.select(*content_cols).where(
                    table.c.video_id == video_id,
                    table.c.generation_task_id == latest_task["task_id"],
                )
            ).mappings().all()
            if any(not _row_content_valid(row, is_segment=is_segment, duration=duration) for row in all_rows):
                raise ReviewError(409, "CONTENT_NOT_READY")
            if video["content_version"] != request.expected_content_version:
                raise ReviewError(409, "CONTENT_CONFLICT", current_content_version=video["content_version"])

            before_unconfirmed = _pending_count(connection, table, video_id)
            if before_unconfirmed > 0:
                result = connection.execute(
                    table.update()
                    .where(table.c.video_id == video_id, table.c.confirmation == "pending")
                    .values(confirmation="confirmed")
                )
                confirmed_count = int(result.rowcount or 0)
                if confirmed_count > 0:
                    connection.execute(
                        _LOGS.insert().values(
                            revision_id=uuid4(),
                            video_id=video_id,
                            action="confirm",
                            operator_id=operator_id,
                            old_value={"target_type": request.target_type, "unconfirmed": before_unconfirmed},
                            new_value={
                                "target_type": request.target_type,
                                "unconfirmed": 0,
                                "confirmed_count": confirmed_count,
                            },
                            operated_at=now,
                        )
                    )
            else:
                confirmed_count = 0

        return ReviewConfirmResponse(
            confirmed_count=confirmed_count,
            unconfirmed=_unconfirmed_counts(connection, video_id),
        )


def submit_review(
    engine: Engine,
    course_id: UUID,
    video_id: UUID,
    actor_id: UUID,
) -> ReviewSubmissionResponse:
    """写入审核提交记录；复用发布前批次就绪校验，允许仍有待确认项，视频保持 pending_review。"""
    with engine.begin() as connection:
        video = _lock_video(connection, course_id, video_id)
        if video["video_status"] == "published":
            raise ReviewError(409, "VIDEO_ALREADY_PUBLISHED")
        duration = _valid_duration(video["duration_seconds"])
        if video["video_status"] != "pending_review" or duration is None:
            raise ReviewError(409, "CONTENT_NOT_READY")

        _require_ready_batch(connection, video_id, duration)

        submission_id = uuid4()
        now = datetime.now(UTC)
        connection.execute(
            _SUBMISSIONS.insert().values(
                submission_id=submission_id,
                video_id=video_id,
                submitted_by=actor_id,
                submitted_at=now,
            )
        )
        return ReviewSubmissionResponse(
            submission_id=submission_id,
            video_id=video_id,
            submitted_by=actor_id,
            submitted_at=now,
            unconfirmed=_unconfirmed_counts(connection, video_id),
        )


def publish_video(
    engine: Engine,
    course_id: UUID,
    video_id: UUID,
    actor_id: UUID,
) -> VideoPublicationResponse:
    """教师发布视频；在同一视频行锁事务内复核批次完整性与两类未确认数。"""
    with engine.begin() as connection:
        video = _lock_video(connection, course_id, video_id)
        if video["video_status"] == "draft":
            raise ReviewError(409, "CONTENT_NOT_READY")

        duration = _valid_duration(video["duration_seconds"])
        if duration is None:
            raise ReviewError(409, "CONTENT_NOT_READY")

        _require_ready_batch(connection, video_id, duration)

        unconfirmed = _unconfirmed_counts(connection, video_id)
        if unconfirmed.subtitle_segment > 0 or unconfirmed.chapter > 0:
            raise ReviewError(409, "CONTENT_NOT_CONFIRMED", unconfirmed=unconfirmed.model_dump())

        if video["video_status"] == "published" and video["published_at"] is not None:
            return VideoPublicationResponse(
                video_id=video_id, video_status="published", published_at=video["published_at"],
            )

        old_status = video["video_status"]
        old_published_at = _iso_utc(video["published_at"])
        now = datetime.now(UTC)
        connection.execute(
            _VIDEOS.update()
            .where(_VIDEOS.c.video_id == video_id)
            .values(video_status="published", published_at=now)
        )
        connection.execute(
            _LOGS.insert().values(
                revision_id=uuid4(),
                video_id=video_id,
                action="publish",
                operator_id=actor_id,
                old_value={"video_status": old_status, "published_at": old_published_at},
                new_value={"video_status": "published", "published_at": _iso_utc(now)},
                operated_at=now,
            )
        )
        return VideoPublicationResponse(video_id=video_id, video_status="published", published_at=now)
