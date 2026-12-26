"""为视频外发授权补充教师确认的接收平台（Issue #26）。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "external_processing_authorizations",
        sa.Column("recipients", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.create_check_constraint(
        "ck_external_auth_recipients",
        "external_processing_authorizations",
        "recipients IS NULL"
        " OR (services = ARRAY['asr'] AND recipients = '{\"asr\": \"bailian\"}'::jsonb)"
        " OR (services = ARRAY['asr', 'llm'] AND recipients = '{\"asr\": \"bailian\", \"llm\": \"tongji\"}'::jsonb)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_external_auth_recipients", "external_processing_authorizations", type_="check")
    op.drop_column("external_processing_authorizations", "recipients")
