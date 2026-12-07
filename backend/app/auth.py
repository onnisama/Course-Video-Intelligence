"""账号验证和服务端登录会话。"""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from pydantic import BaseModel
import sqlalchemy as sa
from sqlalchemy.engine import Engine

USERNAME_MAX_LENGTH = 128
PASSWORD_MAX_LENGTH = 1024
SESSION_LIFETIME = timedelta(hours=8)
_password_hasher = PasswordHasher(time_cost=2, memory_cost=19 * 1024, parallelism=1)
# 未知账号也执行一次密码校验，减少可用于枚举账号的时间差。
_dummy_hash = _password_hasher.hash(token_urlsafe(32))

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


class UserIdentity(BaseModel):
    id: UUID
    username: str


def create_account(engine: Engine, username: str, password: str) -> UserIdentity:
    """创建账号，用于受控的本地测试数据初始化。"""
    identity = UserIdentity(id=uuid4(), username=username)
    password_hash = _password_hasher.hash(password)
    with engine.begin() as connection:
        connection.execute(
            users.insert().values(**identity.model_dump(), password_hash=password_hash, is_active=True)
        )
    return identity


def _token_digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def _verify_password(password_hash: str, password: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, password)
    except (InvalidHashError, VerificationError):
        return False


def start_session(engine: Engine, username: str, password: str) -> tuple[UserIdentity, str] | None:
    with engine.connect() as connection:
        account = connection.execute(sa.select(users).where(users.c.username == username)).one_or_none()

    password_hash = account.password_hash if account is not None else _dummy_hash
    if not _verify_password(password_hash, password) or account is None or not account.is_active:
        return None

    token = token_urlsafe(32)
    # 创建会话时再次核对账号，避免身份验证期间停用账号仍能登录。
    insert_session = login_sessions.insert().from_select(
        ["id", "user_id", "token_digest", "expires_at"],
        sa.select(
            sa.literal(uuid4(), type_=sa.Uuid()),
            users.c.id,
            sa.literal(_token_digest(token)),
            sa.literal(datetime.now(UTC) + SESSION_LIFETIME, type_=sa.DateTime(timezone=True)),
        ).where(users.c.id == account.id, users.c.is_active, users.c.password_hash == password_hash),
    ).returning(login_sessions.c.id)
    with engine.begin() as connection:
        session_id = connection.execute(insert_session).scalar_one_or_none()

    if session_id is None:
        return None
    return UserIdentity(id=account.id, username=account.username), token


def read_session(engine: Engine, token: str) -> UserIdentity | None:
    query = (
        sa.select(users.c.id, users.c.username)
        .join(login_sessions, login_sessions.c.user_id == users.c.id)
        .where(
            login_sessions.c.token_digest == _token_digest(token),
            login_sessions.c.revoked_at.is_(None),
            login_sessions.c.expires_at > datetime.now(UTC),
            users.c.is_active,
        )
    )
    with engine.connect() as connection:
        identity = connection.execute(query).one_or_none()
    return UserIdentity(id=identity.id, username=identity.username) if identity is not None else None


def revoke_session(engine: Engine, token: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            login_sessions.update()
            .where(login_sessions.c.token_digest == _token_digest(token), login_sessions.c.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
        )
