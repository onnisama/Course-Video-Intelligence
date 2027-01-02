"""后端和数据库迁移共用的 PostgreSQL 连接配置。"""

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path

from dotenv import dotenv_values
import sqlalchemy as sa
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import SQLAlchemyError

_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"

# 默认池容量覆盖 #33 的 20 并发基线，总上限 30 安全低于 PostgreSQL 默认 max_connections=100。
DEFAULT_POOL_SIZE = 20
DEFAULT_MAX_OVERFLOW = 10


def load_settings() -> dict[str, str | None]:
    """从仓库根目录的 .env 和进程环境读取配置，进程环境优先。"""
    return {**dotenv_values(_ENV_FILE, interpolate=False), **os.environ}


def _parse_int_setting(
    settings: dict[str, str | None], name: str, default: int, *, minimum: int, description: str,
) -> int:
    raw = settings.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
        if value < minimum:
            raise ValueError
    except ValueError:
        raise ValueError(f"{name} 必须是{description}。") from None
    return value


@contextmanager
def use_connection(
    engine: Engine, connection: sa.Connection | None = None,
) -> Iterator[sa.Connection]:
    """复用调用方已借出的连接；未传入时从引擎临时借用并自动归还。"""
    if connection is not None:
        yield connection
        return
    with engine.connect() as managed:
        yield managed


def create_database_engine() -> Engine:
    settings = load_settings()
    password = settings.get("POSTGRES_PASSWORD")
    if not password:
        raise ValueError("请在环境变量或仓库根目录的 .env 中设置 POSTGRES_PASSWORD。")

    try:
        port = int(settings.get("POSTGRES_PORT") or "5432")
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise ValueError("POSTGRES_PORT 必须是 1 到 65535 的整数。") from None

    pool_size = _parse_int_setting(
        settings, "POSTGRES_POOL_SIZE", DEFAULT_POOL_SIZE, minimum=1, description="大于或等于 1 的整数",
    )
    max_overflow = _parse_int_setting(
        settings, "POSTGRES_MAX_OVERFLOW", DEFAULT_MAX_OVERFLOW, minimum=0, description="大于或等于 0 的整数",
    )

    url = URL.create(
        "postgresql+psycopg",
        username=settings.get("POSTGRES_USER") or "course_video",
        password=password,
        host=settings.get("POSTGRES_HOST") or "127.0.0.1",
        port=port,
        database=settings.get("POSTGRES_DB") or "course_video",
    )
    return create_engine(
        url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )


def _main() -> None:
    try:
        engine = create_database_engine()
    except ValueError as error:
        raise SystemExit(str(error)) from None

    try:
        with engine.connect() as connection:
            print(connection.execute(text("SELECT 1")).scalar_one())
    except SQLAlchemyError:
        raise SystemExit("PostgreSQL 连接检查失败，请确认数据库已启动且连接参数正确。") from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    _main()
