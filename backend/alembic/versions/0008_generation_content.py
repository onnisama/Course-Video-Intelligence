"""保存生成批次的视频时长、字幕片段和章节摘要（#86）。"""

from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def _create_content_table(name: str, pk: str, *content) -> None:
    op.create_table(
        name,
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
    )
    op.create_index(f"ix_{name}_video_start_sequence", name, ["video_id", "start_seconds", "sequence_no"])
    op.create_index(f"ix_{name}_batch", name, ["generation_task_id"])


def upgrade() -> None:
    # 已上传视频的时长在首次完整生成时写入，历史数据无需回填。
    op.add_column("videos", sa.Column("duration_seconds", sa.Numeric(), nullable=True))
    op.create_check_constraint(
        "ck_videos_duration", "videos",
        "duration_seconds IS NULL OR (duration_seconds >= 0 AND duration_seconds < 'Infinity')",
    )
    _create_content_table(
        "subtitle_segments", "segment_id",
        sa.Column("text", sa.Text(), nullable=False),
        sa.CheckConstraint("length(trim(text)) > 0", name="ck_subtitle_segments_text"),
    )
    _create_content_table(
        "chapters", "chapter_id",
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.CheckConstraint("length(trim(title)) BETWEEN 1 AND 200", name="ck_chapters_title"),
        sa.CheckConstraint("length(trim(summary)) BETWEEN 1 AND 2000", name="ck_chapters_summary"),
    )


def downgrade() -> None:
    op.drop_table("chapters")
    op.drop_table("subtitle_segments")
    op.drop_constraint("ck_videos_duration", "videos", type_="check")
    op.drop_column("videos", "duration_seconds")
