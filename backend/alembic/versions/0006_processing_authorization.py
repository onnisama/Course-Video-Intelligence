"""保存视频外发授权及确认和撤销记录（Issue #26）。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "external_processing_authorizations",
        sa.Column("authorization_id", sa.Uuid(), primary_key=True),
        sa.Column("video_id", sa.Uuid(), sa.ForeignKey("videos.video_id"), nullable=False),
        sa.Column("confirmed_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("services", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("data_categories", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("valid_until", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.CheckConstraint("(revoked_at IS NULL) = (revoked_by IS NULL)", name="ck_external_auth_revocation"),
        sa.CheckConstraint("length(trim(purpose)) BETWEEN 1 AND 200", name="ck_external_auth_purpose"),
        sa.CheckConstraint("valid_until IS NULL OR valid_until > confirmed_at", name="ck_external_auth_valid_until"),
        sa.CheckConstraint("services IN (ARRAY['asr'], ARRAY['asr', 'llm'])", name="ck_external_auth_services"),
        sa.CheckConstraint(
            "data_categories IN (ARRAY['audio'], ARRAY['subtitle_text'], "
            "ARRAY['audio', 'subtitle_text'], ARRAY['subtitle_text', 'audio'])",
            name="ck_external_auth_categories",
        ),
        sa.UniqueConstraint("authorization_id", "video_id", name="uq_external_auth_id_video"),
    )
    op.create_index(
        "uq_external_auth_unrevoked_video", "external_processing_authorizations", ["video_id"],
        unique=True, postgresql_where=sa.text("revoked_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_external_auth_unrevoked_video", table_name="external_processing_authorizations")
    op.drop_table("external_processing_authorizations")
