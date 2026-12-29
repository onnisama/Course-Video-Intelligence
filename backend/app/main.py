"""FastAPI 应用入口。"""

import logging

from fastapi import FastAPI

from app import processing_authorization
from app.auth_routes import create_auth_router, get_auth_cookie_name
from app.course_member_routes import create_course_member_router
from app.course_routes import create_course_router
from app.database import load_settings
from app.feedback_routes import create_feedback_router
from app.generation_notifications import configured_notifier
from app.generation_providers import configured_processor
from app.generation_worker import GenerationProcessor, recovery_lifespan
from app.review_routes import create_review_router
from app.search_routes import create_search_router
from app.video_routes import create_video_router

_LOG = logging.getLogger(__name__)


def _load_generation_processor() -> GenerationProcessor | None:
    settings = load_settings()
    try:
        return configured_processor(settings, recipients_for=processing_authorization.recipients_for)
    except ValueError:
        # 配置校验失败只停用新任务，不输出可能含凭据的配置值或原始异常。
        _LOG.warning("生成服务配置无效，暂停受理生成任务。请检查百炼工作空间 ID 和两项服务的超时设置。")
        return None


def read_health() -> dict[str, str]:
    """返回后端服务存活状态。

    前端经 Vite 开发代理请求本接口，用于确认前后端连通性。
    """
    return {"status": "ok"}


def create_app(*, generation_processor: GenerationProcessor | None = None) -> FastAPI:
    app = FastAPI(
        title="Course Video Intelligence API", version="0.1.0",
        # 恢复从数据库核对已受理的任务，通知在状态提交后尝试发送。
        lifespan=recovery_lifespan,
    )
    app.state.generation_notifier = configured_notifier(load_settings())
    app.add_api_route("/api/health", read_health, methods=["GET"])
    cookie_name = get_auth_cookie_name()
    app.include_router(create_auth_router(cookie_name))
    app.include_router(create_course_router(cookie_name))
    app.include_router(create_course_member_router(cookie_name))
    app.include_router(create_video_router(
        cookie_name, generation_processor=generation_processor, generation_notifier=app.state.generation_notifier,
    ))
    app.include_router(create_review_router(cookie_name))
    app.include_router(create_search_router(cookie_name))
    app.include_router(create_feedback_router(cookie_name))
    return app


app = create_app(generation_processor=_load_generation_processor())
