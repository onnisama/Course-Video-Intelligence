"""创建视频生成尝试和并发约束（#11、#12）。"""

from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generation_tasks",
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
    )
    op.create_index(
        "uq_generation_tasks_processing_video", "generation_tasks", ["video_id"], unique=True,
        postgresql_where=sa.text("progress = 'processing'"),
    )


def downgrade() -> None:
    op.drop_index("uq_generation_tasks_processing_video", table_name="generation_tasks")
    op.drop_table("generation_tasks")
