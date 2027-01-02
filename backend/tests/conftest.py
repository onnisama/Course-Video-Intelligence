"""课程与权限测试共用的数据库夹具。"""

import os
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.pool import StaticPool

from app import models


@pytest.fixture(autouse=True)
def isolate_default_database(monkeypatch):
    # 启动恢复不能误连开发者 .env 中的数据库。任务测试注入隔离引擎，PG 用例另读 TEST_POSTGRES_URL。
    monkeypatch.setenv("POSTGRES_PASSWORD", "")
    for key in ("AURABOT_ORIGIN", "AURABOT_TOKEN", "AURABOT_DSH_COOKIE", "AURABOT_QQ_BINDINGS_PATH"):
        monkeypatch.setenv(key, "")


def _enable_foreign_keys(engine):
    """让该引擎的每个新连接都启用外键约束，覆盖命令行测试的多次连接。"""

    @event.listens_for(engine, "connect")
    def _set_pragma(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.close()


@pytest.fixture
def engine():
    engine = sa.create_engine(
        "sqlite+pysqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    _enable_foreign_keys(engine)
    with engine.begin() as connection:
        models.metadata.create_all(connection)
    yield engine
    engine.dispose()


@pytest.fixture
def file_engine():
    """命令行测试需要跨连接保留数据的数据库，使用工作区内的临时文件。"""
    path = Path(__file__).resolve().parent / f".cli-fixture-{uuid4().hex}.db"
    engine = sa.create_engine(f"sqlite+pysqlite:///{path.as_posix()}")
    _enable_foreign_keys(engine)
    with engine.begin() as connection:
        models.metadata.create_all(connection)
    try:
        yield engine
    finally:
        engine.dispose()
        path.unlink(missing_ok=True)


@pytest.fixture
def postgres_engine():
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        if os.environ.get("REQUIRE_POSTGRES_TESTS") == "1":
            pytest.fail("已启用 REQUIRE_POSTGRES_TESTS，但未设置 TEST_POSTGRES_URL。")
        pytest.skip("未设置 TEST_POSTGRES_URL，跳过真实 PostgreSQL 回归测试。")

    schema = f"test_video_{uuid4().hex}"
    admin_engine = sa.create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
    assert admin_engine.dialect.name == "postgresql", "TEST_POSTGRES_URL 必须指向 PostgreSQL 数据库。"

    with admin_engine.begin() as connection:
        connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')

    engine = sa.create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5, "options": f"-c search_path={schema}"},
    )
    try:
        with engine.begin() as connection:
            models.metadata.create_all(connection)
        yield engine
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        admin_engine.dispose()
