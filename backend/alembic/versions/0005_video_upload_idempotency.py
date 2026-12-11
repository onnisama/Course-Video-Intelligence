"""按课程和上传人记录视频上传幂等键（Issue #9）。"""

from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("videos", sa.Column("idempotency_key", sa.String(64), nullable=True))
    op.create_unique_constraint("uq_videos_upload_key", "videos", ["course_id", "uploaded_by", "idempotency_key"])


def downgrade() -> None:
    op.drop_constraint("uq_videos_upload_key", "videos", type_="unique")
    op.drop_column("videos", "idempotency_key")
