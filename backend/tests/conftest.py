"""课程与权限测试共用的数据库夹具。"""

from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.pool import StaticPool

from app import models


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
