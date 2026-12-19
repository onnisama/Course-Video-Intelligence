"""数据库引擎的进程级单例，供各路由模块复用。"""

from functools import lru_cache

from sqlalchemy.engine import Engine

from app.database import create_database_engine


class EngineUnavailable(RuntimeError):
    """数据库连接配置不可用。"""


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """按仓库根目录 .env 和进程环境创建引擎，配置缺失时抛 EngineUnavailable。"""
    try:
        return create_database_engine()
    except ValueError as exc:
        raise EngineUnavailable(str(exc)) from None
