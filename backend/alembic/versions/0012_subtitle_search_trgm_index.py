"""启用 pg_trgm 扩展并为已确认字幕文本新增部分 GIN 索引（#33）。

本 Alembic 迁移与 0006/0007/0010/0011 一致，仅面向 PostgreSQL 执行；
SQLite 仅通过 models.metadata.create_all 用于非 PG 单元测试。
"""

from alembic import context, op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def _quoted_trgm_schema() -> str:
    if context.is_offline_mode():
        return "public"
    bind = op.get_bind()
    ext_schema = bind.exec_driver_sql(
        "SELECT n.nspname FROM pg_extension e "
        "JOIN pg_namespace n ON n.oid = e.extnamespace "
        "WHERE e.extname = 'pg_trgm'"
    ).scalar_one()
    return bind.dialect.identifier_preparer.quote(ext_schema)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")
    quoted_schema = _quoted_trgm_schema()
    op.create_index(
        "ix_subtitle_segments_text_trgm",
        "subtitle_segments",
        ["text"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"text": f"{quoted_schema}.gin_trgm_ops"},
        postgresql_with={"fastupdate": "off"},
        postgresql_where=sa.text("confirmation = 'confirmed'"),
    )


def downgrade() -> None:
    op.drop_index("ix_subtitle_segments_text_trgm", table_name="subtitle_segments")
