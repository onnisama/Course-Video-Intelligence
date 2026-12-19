"""新增课程视频元数据表（Issue #9）。"""

from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "videos",
        sa.Column("video_id", sa.Uuid(), primary_key=True),
        sa.Column("course_id", sa.Uuid(), nullable=False),
        sa.Column("uploaded_by", sa.Uuid(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("original_filename", sa.Text(), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("video_status", sa.Text(), nullable=False, server_default="draft"),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("media_type", sa.Text(), nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], name="fk_videos_course_id"),
        sa.ForeignKeyConstraint(["uploaded_by"], ["users.id"], name="fk_videos_uploaded_by"),
        sa.CheckConstraint("video_status IN ('draft', 'pending_review', 'published')", name="ck_videos_video_status"),
        sa.CheckConstraint("size_bytes > 0", name="ck_videos_size_bytes_positive"),
        sa.UniqueConstraint("storage_key", name="uq_videos_storage_key"),
    )
    op.create_index("ix_videos_course_uploaded_at", "videos", ["course_id", "uploaded_at"])


def downgrade() -> None:
    op.drop_index("ix_videos_course_uploaded_at", table_name="videos")
    op.drop_table("videos")
