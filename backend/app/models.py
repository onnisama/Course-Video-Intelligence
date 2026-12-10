"""数据库表定义。

表结构以 Alembic 迁移为准，本模块供后端代码引用表和列，避免各处重复声明。
"""

import sqlalchemy as sa

USERNAME_MAX_LENGTH = 128

metadata = sa.MetaData()

users = sa.Table(
    "users",
    metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("username", sa.String(USERNAME_MAX_LENGTH), nullable=False),
    sa.Column("password_hash", sa.Text(), nullable=False),
    sa.Column("is_active", sa.Boolean(), nullable=False),
    sa.UniqueConstraint("username", name="uq_users_username"),
)

login_sessions = sa.Table(
    "login_sessions",
    metadata,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column(
        "user_id", sa.Uuid(), sa.ForeignKey("users.id", name="fk_login_sessions_user_id"),
        nullable=False, index=True,
    ),
    sa.Column("token_digest", sa.String(64), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint("token_digest", name="uq_login_sessions_token_digest"),
)
