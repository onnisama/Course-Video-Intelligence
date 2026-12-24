"""新增视频发布时间、内容版本、审核提交记录和修订留痕表（#17、#18）。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("videos", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "videos",
        sa.Column("content_version", sa.Integer(), server_default="0", nullable=False),
    )
    op.create_check_constraint("ck_videos_content_version", "videos", "content_version >= 0")

    op.create_table(
        "review_submissions",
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
    )
    op.create_index(
        "ix_review_submissions_video_submitted_at",
        "review_submissions",
        ["video_id", "submitted_at"],
    )

    json_payload = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")
    op.create_table(
        "revision_logs",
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
        sa.Column("old_value", json_payload, nullable=False),
        sa.Column("new_value", json_payload, nullable=False),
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
    )
    op.create_index("ix_revision_logs_video_id", "revision_logs", ["video_id", "operated_at"])
    op.create_index("ix_revision_logs_segment_id", "revision_logs", ["segment_id", "operated_at"])
    op.create_index("ix_revision_logs_chapter_id", "revision_logs", ["chapter_id", "operated_at"])
    op.create_index("ix_revision_logs_operator_id", "revision_logs", ["operator_id", "operated_at"])


def downgrade() -> None:
    op.drop_index("ix_revision_logs_operator_id", table_name="revision_logs")
    op.drop_index("ix_revision_logs_chapter_id", table_name="revision_logs")
    op.drop_index("ix_revision_logs_segment_id", table_name="revision_logs")
    op.drop_index("ix_revision_logs_video_id", table_name="revision_logs")
    op.drop_table("revision_logs")

    op.drop_index("ix_review_submissions_video_submitted_at", table_name="review_submissions")
    op.drop_table("review_submissions")

    op.drop_constraint("ck_videos_content_version", "videos", type_="check")
    op.drop_column("videos", "content_version")
    op.drop_column("videos", "published_at")
