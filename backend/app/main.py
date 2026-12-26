"""FastAPI 应用入口。"""

from fastapi import FastAPI

from app import processing_authorization
from app.auth_routes import create_auth_router, get_auth_cookie_name
from app.course_member_routes import create_course_member_router
from app.course_routes import create_course_router
from app.database import load_settings
from app.generation_providers import configured_processor
from app.generation_worker import GenerationProcessor, recovery_lifespan
from app.review_routes import create_review_router
from app.video_routes import create_video_router


def read_health() -> dict[str, str]:
    """返回后端服务存活状态。

    前端经 Vite 开发代理请求本接口，用于确认前后端连通性。
    """
    return {"status": "ok"}


def create_app(*, generation_processor: GenerationProcessor | None = None) -> FastAPI:
    app = FastAPI(
        title="Course Video Intelligence API", version="0.1.0",
        lifespan=recovery_lifespan if generation_processor is not None else None,
    )
    app.add_api_route("/api/health", read_health, methods=["GET"])
    cookie_name = get_auth_cookie_name()
    app.include_router(create_auth_router(cookie_name))
    app.include_router(create_course_router(cookie_name))
    app.include_router(create_course_member_router(cookie_name))
    app.include_router(create_video_router(cookie_name, generation_processor=generation_processor))
    app.include_router(create_review_router(cookie_name))
    return app


app = create_app(
    generation_processor=configured_processor(
        load_settings(), recipients_for=processing_authorization.recipients_for,
    ),
)
