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

from app.database import use_connection
from app.models import USERNAME_MAX_LENGTH, course_members, login_sessions, metadata, users

PASSWORD_MAX_LENGTH = 1024
SESSION_LIFETIME = timedelta(hours=8)
_password_hasher = PasswordHasher(time_cost=2, memory_cost=19 * 1024, parallelism=1)
# 未知账号也执行一次密码校验，减少可用于枚举账号的时间差。
_dummy_hash = _password_hasher.hash(token_urlsafe(32))

# 表定义集中在 app.models，此处保留同名引用供既有调用方使用。


class UserIdentity(BaseModel):
    id: UUID
    username: str


def normalize_username(username: str) -> str:
    """校验并规范化账号名，供登录、成员查找和测试账号初始化共用。"""
    if not isinstance(username, str):
        raise ValueError("账号名必须是字符串。")
    normalized = username.strip()
    if not 1 <= len(normalized) <= USERNAME_MAX_LENGTH:
        raise ValueError(f"账号名长度应在 1 到 {USERNAME_MAX_LENGTH} 个字符之间。")
    if "\x00" in normalized:
        raise ValueError("账号名包含非法字符。")
    return normalized


def create_account(engine: Engine, username: str, password: str) -> UserIdentity:
    """创建账号，用于受控的本地测试数据初始化。"""
    with engine.begin() as connection:
        return _create_account(connection, username, password)


def _create_account(connection: sa.Connection, username: str, password: str) -> UserIdentity:
    """在调用方的事务中创建账号，供需要原子提交的初始化流程使用。"""
    normalized = normalize_username(username)
    identity = UserIdentity(id=uuid4(), username=normalized)
    password_hash = _password_hasher.hash(password)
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
    if "\x00" in username:
        _verify_password(_dummy_hash, password)
        return None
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


def read_session(
    engine: Engine, token: str, *, connection: sa.Connection | None = None,
) -> UserIdentity | None:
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
    with use_connection(engine, connection) as conn:
        identity = conn.execute(query).one_or_none()
    return UserIdentity(id=identity.id, username=identity.username) if identity is not None else None


def read_session_with_course_role(
    engine: Engine, token: str, course_id: UUID, *, connection: sa.Connection | None = None,
) -> tuple[UserIdentity, str | None] | None:
    """在单次查询中读取有效登录会话及目标课程角色，未登录或失效时返回 None。"""
    query = (
        sa.select(users.c.id, users.c.username, course_members.c.role)
        .select_from(
            login_sessions.join(users, users.c.id == login_sessions.c.user_id).outerjoin(
                course_members,
                sa.and_(
                    course_members.c.user_id == users.c.id,
                    course_members.c.course_id == course_id,
                ),
            )
        )
        .where(
            login_sessions.c.token_digest == _token_digest(token),
            login_sessions.c.revoked_at.is_(None),
            login_sessions.c.expires_at > datetime.now(UTC),
            users.c.is_active,
        )
    )
    with use_connection(engine, connection) as conn:
        row = conn.execute(query).one_or_none()
    if row is None:
        return None
    return UserIdentity(id=row.id, username=row.username), row.role


def revoke_session(engine: Engine, token: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            login_sessions.update()
            .where(login_sessions.c.token_digest == _token_digest(token), login_sessions.c.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
        )
