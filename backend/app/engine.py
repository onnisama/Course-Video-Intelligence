"""应用共享的数据库引擎。"""

from functools import lru_cache

from sqlalchemy.engine import Engine

from app.database import create_database_engine


class EngineUnavailable(RuntimeError):
    """数据库连接配置缺失或无效。"""


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """创建并缓存应用引擎，配置错误以领域异常暴露给路由层。"""
    try:
        return create_database_engine()
    except ValueError as error:
        raise EngineUnavailable("数据库连接配置不可用。") from error
