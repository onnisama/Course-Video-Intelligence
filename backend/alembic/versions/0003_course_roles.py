"""新增课程、课程成员关系和创建课程权限。

对应 Issue #49：教师、助教和学生的课程角色及基础权限。课程成员关系的唯一约束和
教师角色保护规则见 docs/design/course-permissions.md。
"""

from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("can_create_course", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "courses",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_courses_created_by"),
    )
    op.create_table(
        "course_members",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("course_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("granted_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('teacher', 'ta', 'student')", name="ck_course_members_role"),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], name="fk_course_members_course_id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_course_members_user_id"),
        sa.ForeignKeyConstraint(["granted_by"], ["users.id"], name="fk_course_members_granted_by"),
        sa.UniqueConstraint("course_id", "user_id", name="uq_course_members_course_user"),
    )
    op.create_index("ix_course_members_course_id", "course_members", ["course_id"])
    op.create_index("ix_course_members_user_id", "course_members", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_course_members_user_id", table_name="course_members")
    op.drop_index("ix_course_members_course_id", table_name="course_members")
    op.drop_table("course_members")
    op.drop_table("courses")
    op.drop_column("users", "can_create_course")
