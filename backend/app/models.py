"""数据库表定义。

表结构以 Alembic 迁移为准，本模块供后端代码引用表和列，避免各处重复声明。
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

USERNAME_MAX_LENGTH = 128
COURSE_TITLE_MAX_LENGTH = 200

metadata = sa.MetaData()

users = sa.Table(
    "users",
    metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("username", sa.String(USERNAME_MAX_LENGTH), nullable=False),
    sa.Column("password_hash", sa.Text(), nullable=False),
    sa.Column("is_active", sa.Boolean(), nullable=False),
    # 创建课程的权限由组内确认后授予，不在任何接口中由客户端指定。
    sa.Column("can_create_course", sa.Boolean(), nullable=False, server_default=sa.false()),
    sa.UniqueConstraint("username", name="uq_users_username"),
)

login_sessions = sa.Table(
    "login_sessions",
    metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column(
        "user_id", sa.Uuid(), sa.ForeignKey("users.id", name="fk_login_sessions_user_id"),
        nullable=False, index=True,
    ),
    sa.Column("token_digest", sa.String(64), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint("token_digest", name="uq_login_sessions_token_digest"),
)

courses = sa.Table(
    "courses",
    metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("title", sa.String(COURSE_TITLE_MAX_LENGTH), nullable=False),
    sa.Column(
        "created_by", sa.Uuid(), sa.ForeignKey("users.id", name="fk_courses_created_by"), nullable=False,
    ),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

# 角色取值与迁移中的 ck_course_members_role 约束保持一致。
course_members = sa.Table(
    "course_members",
    metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column(
        "course_id", sa.Uuid(), sa.ForeignKey("courses.id", name="fk_course_members_course_id"),
        nullable=False,
    ),
    sa.Column(
        "user_id", sa.Uuid(), sa.ForeignKey("users.id", name="fk_course_members_user_id"),
        nullable=False, index=True,
    ),
    sa.Column("role", sa.String(32), nullable=False),
    sa.Column(
        "granted_by", sa.Uuid(), sa.ForeignKey("users.id", name="fk_course_members_granted_by"),
        nullable=False,
    ),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("role IN ('teacher', 'ta', 'student')", name="ck_course_members_role"),
    sa.UniqueConstraint("course_id", "user_id", name="uq_course_members_course_user"),
)

videos = sa.Table(
    "videos",
    metadata,
    sa.Column("video_id", sa.Uuid(), primary_key=True),
    sa.Column(
        "course_id", sa.Uuid(), sa.ForeignKey("courses.id", name="fk_videos_course_id"), nullable=False,
    ),
    sa.Column(
        "uploaded_by", sa.Uuid(), sa.ForeignKey("users.id", name="fk_videos_uploaded_by"), nullable=False,
    ),
    sa.Column("title", sa.Text(), nullable=False),
    sa.Column("original_filename", sa.Text(), nullable=False),
    sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("video_status", sa.Text(), nullable=False, server_default="draft"),
    sa.Column("size_bytes", sa.BigInteger(), nullable=False),
    sa.Column("media_type", sa.Text(), nullable=False),
    sa.Column("storage_key", sa.Text(), nullable=False),
    sa.Column("idempotency_key", sa.String(64), nullable=True),
    sa.Column("duration_seconds", sa.Numeric(), nullable=True),
    sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("content_version", sa.Integer(), server_default="0", nullable=False),
    sa.CheckConstraint(
        "duration_seconds IS NULL OR (duration_seconds >= 0 AND duration_seconds < 'Infinity')",
        name="ck_videos_duration",
    ),
    sa.CheckConstraint("content_version >= 0", name="ck_videos_content_version"),
    sa.CheckConstraint("video_status IN ('draft', 'pending_review', 'published')", name="ck_videos_video_status"),
    sa.CheckConstraint("size_bytes > 0", name="ck_videos_size_bytes_positive"),
    sa.UniqueConstraint("storage_key", name="uq_videos_storage_key"),
    sa.UniqueConstraint("course_id", "uploaded_by", "idempotency_key", name="uq_videos_upload_key"),
    sa.Index("ix_videos_course_uploaded_at", "course_id", "uploaded_at"),
)

external_processing_authorizations = sa.Table(
    "external_processing_authorizations",
    metadata,
    sa.Column("authorization_id", sa.Uuid(), primary_key=True),
    sa.Column("video_id", sa.Uuid(), sa.ForeignKey("videos.video_id"), nullable=False),
    sa.Column("confirmed_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("services", postgresql.ARRAY(sa.Text()).with_variant(sa.JSON(), "sqlite"), nullable=False),
    sa.Column("data_categories", postgresql.ARRAY(sa.Text()).with_variant(sa.JSON(), "sqlite"), nullable=False),
    sa.Column("recipients", postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"), nullable=True),
    sa.Column("purpose", sa.Text(), nullable=False),
    sa.Column("valid_until", sa.DateTime(timezone=True)),
    sa.Column("revoked_at", sa.DateTime(timezone=True)),
    sa.Column("revoked_by", sa.Uuid(), sa.ForeignKey("users.id")),
    sa.CheckConstraint("(revoked_at IS NULL) = (revoked_by IS NULL)", name="ck_external_auth_revocation"),
    sa.CheckConstraint("length(trim(purpose)) BETWEEN 1 AND 200", name="ck_external_auth_purpose"),
    sa.CheckConstraint("valid_until IS NULL OR valid_until > confirmed_at", name="ck_external_auth_valid_until"),
    sa.CheckConstraint(
        "services IN (ARRAY['asr'], ARRAY['asr', 'llm'])", name="ck_external_auth_services",
    ).ddl_if(dialect="postgresql"),
    sa.CheckConstraint(
        "data_categories IN (ARRAY['audio'], ARRAY['subtitle_text'], "
        "ARRAY['audio', 'subtitle_text'], ARRAY['subtitle_text', 'audio'])",
        name="ck_external_auth_categories",
    ).ddl_if(dialect="postgresql"),
    sa.CheckConstraint(
        "recipients IS NULL"
        " OR (services = ARRAY['asr'] AND recipients = '{\"asr\": \"bailian\"}'::jsonb)"
        " OR (services = ARRAY['asr', 'llm'] AND recipients = '{\"asr\": \"bailian\", \"llm\": \"tongji\"}'::jsonb)",
        name="ck_external_auth_recipients",
    ).ddl_if(dialect="postgresql"),
    sa.UniqueConstraint("authorization_id", "video_id", name="uq_external_auth_id_video"),
    sa.Index(
        "uq_external_auth_unrevoked_video", "video_id", unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
        sqlite_where=sa.text("revoked_at IS NULL"),
    ),
)

generation_tasks = sa.Table(
    "generation_tasks",
    metadata,
    sa.Column("task_id", sa.Uuid(), primary_key=True),
    sa.Column("video_id", sa.Uuid(), sa.ForeignKey("videos.video_id"), nullable=False),
    sa.Column("attempt_no", sa.Integer(), nullable=False),
    sa.Column("progress", sa.Text(), nullable=False),
    sa.Column("failure_reason", sa.Text()),
    sa.Column("authorization_id", sa.Uuid(), nullable=False),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("finished_at", sa.DateTime(timezone=True)),
    sa.ForeignKeyConstraint(
        ["authorization_id", "video_id"],
        ["external_processing_authorizations.authorization_id", "external_processing_authorizations.video_id"],
        name="fk_generation_tasks_authorization_video",
    ),
    sa.UniqueConstraint("task_id", "video_id", name="uq_generation_tasks_task_video"),
    sa.UniqueConstraint("video_id", "attempt_no", name="uq_generation_tasks_video_attempt"),
    sa.CheckConstraint("attempt_no >= 1", name="ck_generation_tasks_attempt"),
    sa.CheckConstraint(
        "(progress = 'processing' AND finished_at IS NULL AND failure_reason IS NULL)"
        " OR (progress = 'succeeded' AND finished_at IS NOT NULL AND failure_reason IS NULL)"
        " OR (progress = 'failed' AND finished_at IS NOT NULL"
        " AND failure_reason IS NOT NULL AND length(trim(failure_reason)) > 0)",
        name="ck_generation_tasks_progress",
    ),
    sa.Index(
        "uq_generation_tasks_processing_video", "video_id", unique=True,
        postgresql_where=sa.text("progress = 'processing'"), sqlite_where=sa.text("progress = 'processing'"),
    ),
)


def _content_table(name: str, pk: str, *content) -> sa.Table:
    """字幕和章节共享批次、时序、确认状态与修订版本的约束。"""
    return sa.Table(
        name, metadata,
        sa.Column(pk, sa.Uuid(), primary_key=True),
        sa.Column("video_id", sa.Uuid(), sa.ForeignKey("videos.video_id"), nullable=False),
        sa.Column("generation_task_id", sa.Uuid(), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        *content,
        sa.Column("start_seconds", sa.Numeric(), nullable=False),
        sa.Column("end_seconds", sa.Numeric(), nullable=False),
        sa.Column("confirmation", sa.Text(), server_default="pending", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["generation_task_id", "video_id"], ["generation_tasks.task_id", "generation_tasks.video_id"],
            name=f"fk_{name}_task_video",
        ),
        sa.UniqueConstraint("video_id", "sequence_no", name=f"uq_{name}_video_sequence"),
        sa.CheckConstraint("sequence_no >= 1", name=f"ck_{name}_sequence"),
        sa.CheckConstraint(
            "start_seconds >= 0 AND start_seconds < end_seconds AND end_seconds < 'Infinity'",
            name=f"ck_{name}_time",
        ),
        sa.CheckConstraint("confirmation IN ('pending', 'confirmed')", name=f"ck_{name}_confirmation"),
        sa.CheckConstraint("version >= 1", name=f"ck_{name}_version"),
        sa.Index(f"ix_{name}_video_start_sequence", "video_id", "start_seconds", "sequence_no"),
        sa.Index(f"ix_{name}_batch", "generation_task_id"),
    )


subtitle_segments = _content_table(
    "subtitle_segments", "segment_id",
    sa.Column("text", sa.Text(), nullable=False),
    sa.CheckConstraint("length(trim(text)) > 0", name="ck_subtitle_segments_text"),
)

chapters = _content_table(
    "chapters", "chapter_id",
    sa.Column("title", sa.Text(), nullable=False),
    sa.Column("summary", sa.Text(), nullable=False),
    sa.CheckConstraint("length(trim(title)) BETWEEN 1 AND 200", name="ck_chapters_title"),
    sa.CheckConstraint("length(trim(summary)) BETWEEN 1 AND 2000", name="ck_chapters_summary"),
)

review_submissions = sa.Table(
    "review_submissions",
    metadata,
    sa.Column("submission_id", sa.Uuid(), primary_key=True),
    sa.Column(
        "video_id",
        sa.Uuid(),
        sa.ForeignKey("videos.video_id", name="fk_review_submissions_video_id"),
        nullable=False,
    ),
    sa.Column(
        "submitted_by",
        sa.Uuid(),
        sa.ForeignKey("users.id", name="fk_review_submissions_submitted_by"),
        nullable=False,
    ),
    sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
    sa.Index("ix_review_submissions_video_submitted_at", "video_id", "submitted_at"),
)

revision_logs = sa.Table(
    "revision_logs",
    metadata,
    sa.Column("revision_id", sa.Uuid(), primary_key=True),
    sa.Column(
        "video_id",
        sa.Uuid(),
        sa.ForeignKey("videos.video_id", name="fk_revision_logs_video_id", ondelete="RESTRICT"),
        nullable=True,
    ),
    sa.Column(
        "segment_id",
        sa.Uuid(),
        sa.ForeignKey(
            "subtitle_segments.segment_id",
            name="fk_revision_logs_segment_id",
            ondelete="RESTRICT",
        ),
        nullable=True,
    ),
    sa.Column(
        "chapter_id",
        sa.Uuid(),
        sa.ForeignKey(
            "chapters.chapter_id",
            name="fk_revision_logs_chapter_id",
            ondelete="RESTRICT",
        ),
        nullable=True,
    ),
    sa.Column("action", sa.Text(), nullable=False),
    sa.Column(
        "operator_id",
        sa.Uuid(),
        sa.ForeignKey("users.id", name="fk_revision_logs_operator_id"),
        nullable=False,
    ),
    sa.Column("old_value", postgresql.JSONB().with_variant(sa.JSON(), "sqlite"), nullable=False),
    sa.Column("new_value", postgresql.JSONB().with_variant(sa.JSON(), "sqlite"), nullable=False),
    sa.Column("operated_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("action IN ('edit', 'confirm', 'publish')", name="ck_revision_logs_action"),
    sa.CheckConstraint(
        "(CASE WHEN video_id IS NOT NULL THEN 1 ELSE 0 END"
        " + CASE WHEN segment_id IS NOT NULL THEN 1 ELSE 0 END"
        " + CASE WHEN chapter_id IS NOT NULL THEN 1 ELSE 0 END) = 1",
        name="ck_revision_logs_target",
    ),
    sa.CheckConstraint(
        "(action = 'edit' AND video_id IS NULL)"
        " OR action = 'confirm'"
        " OR (action = 'publish' AND video_id IS NOT NULL)",
        name="ck_revision_logs_action_target",
    ),
    sa.Index("ix_revision_logs_video_id", "video_id", "operated_at"),
    sa.Index("ix_revision_logs_segment_id", "segment_id", "operated_at"),
    sa.Index("ix_revision_logs_chapter_id", "chapter_id", "operated_at"),
    sa.Index("ix_revision_logs_operator_id", "operator_id", "operated_at"),
)
