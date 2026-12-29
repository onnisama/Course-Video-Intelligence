"""新增学生错误反馈表 error_feedbacks（#19）。

本 Alembic 迁移与 0006/0007/0010 一致，仅面向 PostgreSQL 执行；
SQLite 仅通过 models.metadata.create_all 用于非 PG 单元测试。
"""

from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

# 与 Python str.isspace()/str.strip() 完全一致的全部 29 个 Unicode 空白码位。
_UNICODE_WHITESPACE_CODEPOINTS = (
    9, 10, 11, 12, 13, 28, 29, 30, 31, 32, 133, 160, 5760,
    8192, 8193, 8194, 8195, 8196, 8197, 8198, 8199, 8200, 8201, 8202,
    8232, 8233, 8239, 8287, 12288,
)
_PG_UNICODE_WHITESPACE_SQL = " || ".join(f"chr({cp})" for cp in _UNICODE_WHITESPACE_CODEPOINTS)


def upgrade() -> None:
    op.create_table(
        "error_feedbacks",
        sa.Column("feedback_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "segment_id",
            sa.Uuid(),
            sa.ForeignKey(
                "subtitle_segments.segment_id",
                name="fk_error_feedbacks_segment_id",
                ondelete="RESTRICT",
            ),
            nullable=True,
        ),
        sa.Column(
            "chapter_id",
            sa.Uuid(),
            sa.ForeignKey(
                "chapters.chapter_id",
                name="fk_error_feedbacks_chapter_id",
                ondelete="RESTRICT",
            ),
            nullable=True,
        ),
        sa.Column(
            "submitted_by",
            sa.Uuid(),
            sa.ForeignKey("users.id", name="fk_error_feedbacks_submitted_by"),
            nullable=False,
        ),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "handled_by",
            sa.Uuid(),
            sa.ForeignKey("users.id", name="fk_error_feedbacks_handled_by"),
            nullable=True,
        ),
        sa.Column("handled_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(CASE WHEN segment_id IS NOT NULL THEN 1 ELSE 0 END"
            " + CASE WHEN chapter_id IS NOT NULL THEN 1 ELSE 0 END) = 1",
            name="ck_error_feedbacks_target",
        ),
        sa.CheckConstraint(
            f"length(btrim(content, {_PG_UNICODE_WHITESPACE_SQL})) BETWEEN 1 AND 200",
            name="ck_error_feedbacks_content",
        ),
        sa.CheckConstraint("status IN ('pending', 'handled')", name="ck_error_feedbacks_status"),
        sa.CheckConstraint(
            "(status = 'pending' AND handled_by IS NULL AND handled_at IS NULL)"
            " OR (status = 'handled' AND handled_by IS NOT NULL AND handled_at IS NOT NULL)",
            name="ck_error_feedbacks_handling",
        ),
    )
    op.create_index(
        "uq_error_feedbacks_pending_segment",
        "error_feedbacks",
        ["submitted_by", "segment_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending' AND segment_id IS NOT NULL"),
    )
    op.create_index(
        "uq_error_feedbacks_pending_chapter",
        "error_feedbacks",
        ["submitted_by", "chapter_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending' AND chapter_id IS NOT NULL"),
    )
    op.create_index("ix_error_feedbacks_segment_id", "error_feedbacks", ["segment_id", "submitted_at"])
    op.create_index("ix_error_feedbacks_chapter_id", "error_feedbacks", ["chapter_id", "submitted_at"])
    op.create_index(
        "ix_error_feedbacks_status_submitted_at",
        "error_feedbacks",
        ["status", "submitted_at", "feedback_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_error_feedbacks_status_submitted_at", table_name="error_feedbacks")
    op.drop_index("ix_error_feedbacks_chapter_id", table_name="error_feedbacks")
    op.drop_index("ix_error_feedbacks_segment_id", table_name="error_feedbacks")
    op.drop_index("uq_error_feedbacks_pending_chapter", table_name="error_feedbacks")
    op.drop_index("uq_error_feedbacks_pending_segment", table_name="error_feedbacks")
    op.drop_table("error_feedbacks")
