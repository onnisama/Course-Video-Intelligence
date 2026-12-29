"""课程错误反馈提交、列表查询与处理服务（#19）。"""

from datetime import UTC, datetime
import logging
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, field_validator
import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from app import auth, courses, models, permissions
from app.courses import PermissionDenied

logger = logging.getLogger(__name__)

FEEDBACK_CONTENT_MAX_LENGTH = models.FEEDBACK_CONTENT_MAX_LENGTH
SUBTITLE_EXCERPT_MAX_LENGTH = 80
MAX_PENDING_CONFLICT_RETRIES = 5

FeedbackTargetType = Literal["subtitle_segment", "chapter"]
FeedbackStatus = Literal["pending", "handled"]
FeedbackStatusFilter = Literal["pending", "handled", "all"]
FeedbackErrorCode = Literal[
    "AUTH_REQUIRED",
    "ORIGIN_FORBIDDEN",
    "FORBIDDEN",
    "TARGET_NOT_FOUND",
    "FEEDBACK_NOT_FOUND",
    "CONTENT_NOT_PUBLISHED",
    "FEEDBACK_ALREADY_PENDING",
    "INVALID_REQUEST",
    "COURSE_UNAVAILABLE",
]

_VIDEOS = models.videos
_SEGMENTS = models.subtitle_segments
_CHAPTERS = models.chapters
_FEEDBACKS = models.error_feedbacks
_USERS = models.users


class FeedbackError(Exception):
    """错误反馈领域的结构化业务异常。"""

    def __init__(self, status_code: int, code: str, **details: Any) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.detail: dict[str, Any] = {"code": code, **details}


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _is_valid_utf8(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _clean_content(value: str) -> str:
    if "\x00" in value or not _is_valid_utf8(value):
        raise ValueError("反馈说明不能包含空字符或无效代理项。")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > FEEDBACK_CONTENT_MAX_LENGTH:
        raise ValueError("反馈说明去除首尾空白后须为 1 到 200 字。")
    return cleaned


class FeedbackCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    target_type: FeedbackTargetType
    target_id: UUID
    content: str

    @field_validator("target_id", mode="before")
    @classmethod
    def parse_target_id(cls, value: object) -> object:
        if isinstance(value, str):
            return UUID(value)
        return value

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        return _clean_content(value)


class FeedbackHandleInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    status: Literal["handled"]


class FeedbackCreatedResponse(BaseModel):
    feedback_id: UUID
    target_type: FeedbackTargetType
    target_id: UUID
    content: str
    status: Literal["pending"]
    submitted_at: AwareDatetime

    @field_validator("submitted_at", mode="before")
    @classmethod
    def normalize_submitted_at(cls, value: datetime) -> datetime:
        return _utc(value)


class FeedbackItemResponse(BaseModel):
    feedback_id: UUID
    target_type: FeedbackTargetType
    target_id: UUID
    video_id: UUID
    video_title: str
    target_excerpt: str
    content: str
    status: FeedbackStatus
    submitted_by: str
    submitted_at: AwareDatetime
    handled_by: str | None
    handled_at: AwareDatetime | None

    @field_validator("submitted_at", mode="before")
    @classmethod
    def normalize_submitted_at(cls, value: datetime) -> datetime:
        return _utc(value)

    @field_validator("handled_at", mode="before")
    @classmethod
    def normalize_handled_at(cls, value: datetime | None) -> datetime | None:
        return _utc(value) if value is not None else None


class FeedbackListResponse(BaseModel):
    items: list[FeedbackItemResponse]
    page: int
    page_size: int
    total: int
    pending_total: int


class FeedbackHandledResponse(BaseModel):
    feedback_id: UUID
    status: Literal["handled"]
    handled_by: str
    handled_at: AwareDatetime

    @field_validator("handled_at", mode="before")
    @classmethod
    def normalize_handled_at(cls, value: datetime) -> datetime:
        return _utc(value)


class FeedbackErrorDetail(BaseModel):
    code: FeedbackErrorCode
    feedback_id: UUID | None = None


class FeedbackErrorResponse(BaseModel):
    detail: FeedbackErrorDetail


def require_feedback_permission(
    engine: Engine,
    identity: auth.UserIdentity,
    course_id: UUID,
    action: permissions.CourseAction,
    *,
    feedback_id: UUID | None = None,
) -> courses.CourseRole:
    """校验反馈操作权限；越权时仅记录脱敏标识，不输出反馈正文。"""
    try:
        return permissions.require_course_permission(engine, identity, course_id, action)
    except PermissionDenied:
        logger.warning(
            "feedback_access_forbidden action=%s user_id=%s course_id=%s feedback_id=%s",
            action.value, identity.id, course_id, feedback_id,
        )
        raise


def _is_pending_unique_violation(exc: IntegrityError) -> bool:
    orig = exc.orig
    diag = getattr(orig, "diag", None)
    constraint = getattr(diag, "constraint_name", None)
    if constraint in ("uq_error_feedbacks_pending_segment", "uq_error_feedbacks_pending_chapter"):
        return True
    message = str(orig)
    return (
        "uq_error_feedbacks_pending_segment" in message
        or "uq_error_feedbacks_pending_chapter" in message
        or "UNIQUE constraint failed: error_feedbacks.submitted_by" in message
    )


def _find_pending_feedback_id(
    connection: Connection,
    *,
    student_id: UUID,
    target_type: FeedbackTargetType,
    target_id: UUID,
) -> UUID | None:
    target_col = _FEEDBACKS.c.segment_id if target_type == "subtitle_segment" else _FEEDBACKS.c.chapter_id
    return connection.scalar(
        sa.select(_FEEDBACKS.c.feedback_id).where(
            _FEEDBACKS.c.submitted_by == student_id,
            target_col == target_id,
            _FEEDBACKS.c.status == "pending",
        )
    )


def submit_feedback(
    engine: Engine,
    course_id: UUID,
    student_id: UUID,
    payload: FeedbackCreateInput,
) -> FeedbackCreatedResponse:
    """学生对本课已发布且已确认的字幕片段或章节提交错误反馈。"""
    if payload.target_type == "subtitle_segment":
        target_table = _SEGMENTS
        target_pk = _SEGMENTS.c.segment_id
    else:
        target_table = _CHAPTERS
        target_pk = _CHAPTERS.c.chapter_id

    with engine.begin() as connection:
        # 1. 先定位所属视频（校验课程归属），再严格按 videos -> target 顺序加共享锁，
        #    避免与审核写事务（videos FOR UPDATE -> target FOR UPDATE）死锁，同时阻止并发重审竞态写入。
        video_id = connection.scalar(
            sa.select(_VIDEOS.c.video_id)
            .select_from(target_table.join(_VIDEOS, _VIDEOS.c.video_id == target_table.c.video_id))
            .where(target_pk == payload.target_id, _VIDEOS.c.course_id == course_id)
        )
        if video_id is None:
            raise FeedbackError(404, "TARGET_NOT_FOUND")

        video_status = connection.scalar(
            sa.select(_VIDEOS.c.video_status)
            .where(_VIDEOS.c.video_id == video_id, _VIDEOS.c.course_id == course_id)
            .with_for_update(read=True)
        )
        if video_status is None:
            raise FeedbackError(404, "TARGET_NOT_FOUND")

        confirmation = connection.scalar(
            sa.select(target_table.c.confirmation)
            .where(target_pk == payload.target_id, target_table.c.video_id == video_id)
            .with_for_update(read=True)
        )
        if confirmation is None:
            raise FeedbackError(404, "TARGET_NOT_FOUND")

        if video_status != "published" or confirmation != "confirmed":
            raise FeedbackError(409, "CONTENT_NOT_PUBLISHED")

        # 2. 限流检查 + 原子插入（依赖部分唯一索引兜底并发提交，并映射为 409 FEEDBACK_ALREADY_PENDING）。
        for attempt in range(MAX_PENDING_CONFLICT_RETRIES):
            existing_id = _find_pending_feedback_id(
                connection,
                student_id=student_id,
                target_type=payload.target_type,
                target_id=payload.target_id,
            )
            if existing_id is not None:
                raise FeedbackError(409, "FEEDBACK_ALREADY_PENDING", feedback_id=str(existing_id))

            feedback_id = uuid4()
            submitted_at = datetime.now(UTC)
            values = {
                "feedback_id": feedback_id,
                "segment_id": payload.target_id if payload.target_type == "subtitle_segment" else None,
                "chapter_id": payload.target_id if payload.target_type == "chapter" else None,
                "submitted_by": student_id,
                "content": payload.content,
                "status": "pending",
                "submitted_at": submitted_at,
                "handled_by": None,
                "handled_at": None,
            }
            try:
                with connection.begin_nested():
                    connection.execute(_FEEDBACKS.insert().values(**values))
            except IntegrityError as exc:
                if not _is_pending_unique_violation(exc):
                    raise
                existing_id = _find_pending_feedback_id(
                    connection,
                    student_id=student_id,
                    target_type=payload.target_type,
                    target_id=payload.target_id,
                )
                if existing_id is not None:
                    raise FeedbackError(409, "FEEDBACK_ALREADY_PENDING", feedback_id=str(existing_id)) from None
                if attempt + 1 >= MAX_PENDING_CONFLICT_RETRIES:
                    logger.warning(
                        "feedback_submit_conflict_retry_exhausted course_id=%s target_type=%s target_id=%s",
                        course_id, payload.target_type, payload.target_id,
                    )
                    raise FeedbackError(503, "COURSE_UNAVAILABLE") from None
                continue

            return FeedbackCreatedResponse(
                feedback_id=feedback_id,
                target_type=payload.target_type,
                target_id=payload.target_id,
                content=payload.content,
                status="pending",
                submitted_at=submitted_at,
            )

    raise FeedbackError(503, "COURSE_UNAVAILABLE")


def _course_feedback_union(
    course_id: UUID,
    *,
    status: FeedbackStatusFilter,
    target_type: FeedbackTargetType | None,
    video_id: UUID | None,
):
    submitter = _USERS.alias("submitter")
    handler = _USERS.alias("handler")
    branches = []

    if target_type in (None, "subtitle_segment"):
        seg_query = (
            sa.select(
                _FEEDBACKS.c.feedback_id,
                sa.literal("subtitle_segment").label("target_type"),
                _FEEDBACKS.c.segment_id.label("target_id"),
                _VIDEOS.c.video_id,
                _VIDEOS.c.title.label("video_title"),
                _SEGMENTS.c.text.label("target_source"),
                _FEEDBACKS.c.content,
                _FEEDBACKS.c.status,
                submitter.c.username.label("submitted_by"),
                _FEEDBACKS.c.submitted_at,
                handler.c.username.label("handled_by"),
                _FEEDBACKS.c.handled_at,
            )
            .select_from(
                _VIDEOS.join(_SEGMENTS, _SEGMENTS.c.video_id == _VIDEOS.c.video_id)
                .join(_FEEDBACKS, _FEEDBACKS.c.segment_id == _SEGMENTS.c.segment_id)
                .join(submitter, submitter.c.id == _FEEDBACKS.c.submitted_by)
                .outerjoin(handler, handler.c.id == _FEEDBACKS.c.handled_by)
            )
            .where(_VIDEOS.c.course_id == course_id)
        )
        if status != "all":
            seg_query = seg_query.where(_FEEDBACKS.c.status == status)
        if video_id is not None:
            seg_query = seg_query.where(_VIDEOS.c.video_id == video_id)
        branches.append(seg_query)

    if target_type in (None, "chapter"):
        chap_query = (
            sa.select(
                _FEEDBACKS.c.feedback_id,
                sa.literal("chapter").label("target_type"),
                _FEEDBACKS.c.chapter_id.label("target_id"),
                _VIDEOS.c.video_id,
                _VIDEOS.c.title.label("video_title"),
                _CHAPTERS.c.title.label("target_source"),
                _FEEDBACKS.c.content,
                _FEEDBACKS.c.status,
                submitter.c.username.label("submitted_by"),
                _FEEDBACKS.c.submitted_at,
                handler.c.username.label("handled_by"),
                _FEEDBACKS.c.handled_at,
            )
            .select_from(
                _VIDEOS.join(_CHAPTERS, _CHAPTERS.c.video_id == _VIDEOS.c.video_id)
                .join(_FEEDBACKS, _FEEDBACKS.c.chapter_id == _CHAPTERS.c.chapter_id)
                .join(submitter, submitter.c.id == _FEEDBACKS.c.submitted_by)
                .outerjoin(handler, handler.c.id == _FEEDBACKS.c.handled_by)
            )
            .where(_VIDEOS.c.course_id == course_id)
        )
        if status != "all":
            chap_query = chap_query.where(_FEEDBACKS.c.status == status)
        if video_id is not None:
            chap_query = chap_query.where(_VIDEOS.c.video_id == video_id)
        branches.append(chap_query)

    if len(branches) == 1:
        return branches[0].subquery()
    return sa.union_all(*branches).subquery()


def _course_pending_total(connection: Connection, course_id: UUID) -> int:
    seg_pending = int(
        connection.scalar(
            sa.select(sa.func.count())
            .select_from(
                _VIDEOS.join(_SEGMENTS, _SEGMENTS.c.video_id == _VIDEOS.c.video_id).join(
                    _FEEDBACKS, _FEEDBACKS.c.segment_id == _SEGMENTS.c.segment_id
                )
            )
            .where(_VIDEOS.c.course_id == course_id, _FEEDBACKS.c.status == "pending")
        )
        or 0
    )
    chap_pending = int(
        connection.scalar(
            sa.select(sa.func.count())
            .select_from(
                _VIDEOS.join(_CHAPTERS, _CHAPTERS.c.video_id == _VIDEOS.c.video_id).join(
                    _FEEDBACKS, _FEEDBACKS.c.chapter_id == _CHAPTERS.c.chapter_id
                )
            )
            .where(_VIDEOS.c.course_id == course_id, _FEEDBACKS.c.status == "pending")
        )
        or 0
    )
    return seg_pending + chap_pending


def list_course_feedback(
    engine: Engine,
    course_id: UUID,
    *,
    status: FeedbackStatusFilter = "pending",
    target_type: FeedbackTargetType | None = None,
    video_id: UUID | None = None,
    page: int = 1,
    page_size: int = 50,
) -> FeedbackListResponse:
    """教师或助教按筛选条件分页查看本课错误反馈，并实时汇总全课未处理数。"""
    conn_ctx = (
        engine.connect().execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
        if engine.dialect.name == "postgresql"
        else engine.connect()
    )
    with conn_ctx as connection:
        pending_total = _course_pending_total(connection, course_id)
        combined = _course_feedback_union(
            course_id,
            status=status,
            target_type=target_type,
            video_id=video_id,
        )
        total = int(connection.scalar(sa.select(sa.func.count()).select_from(combined)) or 0)
        offset = (page - 1) * page_size
        if offset < total:
            rows = connection.execute(
                sa.select(combined)
                .order_by(combined.c.submitted_at.desc(), combined.c.feedback_id.desc())
                .offset(offset)
                .limit(page_size)
            ).mappings().all()
        else:
            rows = []

    items = [
        FeedbackItemResponse(
            feedback_id=row["feedback_id"],
            target_type=row["target_type"],
            target_id=row["target_id"],
            video_id=row["video_id"],
            video_title=row["video_title"],
            target_excerpt=(
                row["target_source"][:SUBTITLE_EXCERPT_MAX_LENGTH]
                if row["target_type"] == "subtitle_segment"
                else row["target_source"]
            ),
            content=row["content"],
            status=row["status"],
            submitted_by=row["submitted_by"],
            submitted_at=row["submitted_at"],
            handled_by=row["handled_by"],
            handled_at=row["handled_at"],
        )
        for row in rows
    ]
    return FeedbackListResponse(
        items=items,
        page=page,
        page_size=page_size,
        total=total,
        pending_total=pending_total,
    )


def _belongs_to_course(course_id: UUID) -> sa.ColumnElement[bool]:
    return sa.or_(
        sa.exists(
            sa.select(sa.literal(1))
            .select_from(_SEGMENTS.join(_VIDEOS, _VIDEOS.c.video_id == _SEGMENTS.c.video_id))
            .where(
                _SEGMENTS.c.segment_id == _FEEDBACKS.c.segment_id,
                _VIDEOS.c.course_id == course_id,
            )
        ),
        sa.exists(
            sa.select(sa.literal(1))
            .select_from(_CHAPTERS.join(_VIDEOS, _VIDEOS.c.video_id == _CHAPTERS.c.video_id))
            .where(
                _CHAPTERS.c.chapter_id == _FEEDBACKS.c.chapter_id,
                _VIDEOS.c.course_id == course_id,
            )
        ),
    )


def handle_feedback(
    engine: Engine,
    course_id: UUID,
    feedback_id: UUID,
    actor_id: UUID,
) -> FeedbackHandledResponse:
    """将本课错误反馈原子标记为已处理；重复标记幂等返回原处理人与处理时间，不改视频状态。"""
    course_filter = _belongs_to_course(course_id)
    now = datetime.now(UTC)
    with engine.begin() as connection:
        connection.execute(
            _FEEDBACKS.update()
            .where(
                _FEEDBACKS.c.feedback_id == feedback_id,
                _FEEDBACKS.c.status == "pending",
                course_filter,
            )
            .values(status="handled", handled_by=actor_id, handled_at=now)
        )
        row = connection.execute(
            sa.select(
                _FEEDBACKS.c.feedback_id,
                _FEEDBACKS.c.status,
                _USERS.c.username.label("handled_by"),
                _FEEDBACKS.c.handled_at,
            )
            .select_from(_FEEDBACKS.join(_USERS, _USERS.c.id == _FEEDBACKS.c.handled_by))
            .where(
                _FEEDBACKS.c.feedback_id == feedback_id,
                _FEEDBACKS.c.status == "handled",
                course_filter,
            )
        ).mappings().one_or_none()
        if row is None:
            raise FeedbackError(404, "FEEDBACK_NOT_FOUND")

    return FeedbackHandledResponse(
        feedback_id=row["feedback_id"],
        status="handled",
        handled_by=row["handled_by"],
        handled_at=row["handled_at"],
    )
