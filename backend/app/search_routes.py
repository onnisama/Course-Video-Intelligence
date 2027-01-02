"""学生课内字幕检索与上下文路由（#28、#30、#33）。"""

from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.security import APIKeyCookie
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import auth, auth_routes, permissions, subtitle_search
from app.courses import PermissionDenied

logger = logging.getLogger(__name__)

_NO_STORE_OPENAPI = {"Cache-Control": {"schema": {"type": "string", "const": "no-store"}}}
_READ_ERRORS = {
    status: {"model": auth_routes.ErrorResponse, "description": description, "headers": _NO_STORE_OPENAPI}
    for status, description in (
        (401, "需要有效的登录会话"),
        (403, "缺少目标课程的 video:play_published 权限"),
        (422, "路径、关键词或分页参数不合法"),
        (503, "检索或视频服务暂不可用"),
    )
}
_CONTEXT_ERRORS = {
    **_READ_ERRORS,
    404: {
        "model": auth_routes.ErrorResponse,
        "description": "视频或字幕片段不存在、不可见、未发布、未确认或归属不符",
        "headers": _NO_STORE_OPENAPI,
    },
}


def _retrieval_error(status_code: int, code: str) -> HTTPException:
    return HTTPException(status_code, detail={"code": code}, headers=auth_routes.NO_STORE)


def _unavailable_code(request: Request) -> str:
    return "COURSE_UNAVAILABLE" if request.url.path.endswith("/subtitle-search") else "VIDEO_SERVICE_UNAVAILABLE"


class RetrievalRoute(APIRoute):
    """统一将检索接口参数错误、权限错误和领域异常转为稳定结构并禁缓存。"""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError:
                raise _retrieval_error(422, "INVALID_REQUEST") from None
            except PermissionDenied:
                raise _retrieval_error(403, "FORBIDDEN") from None
            except subtitle_search.SearchError as exc:
                raise HTTPException(
                    exc.status_code, detail={"code": exc.code}, headers=auth_routes.NO_STORE,
                ) from exc
            except StarletteHTTPException as exc:
                headers = {**(exc.headers or {}), **auth_routes.NO_STORE}
                raise HTTPException(exc.status_code, detail=exc.detail, headers=headers) from exc
            except SQLAlchemyError:
                return JSONResponse(
                    {"detail": {"code": _unavailable_code(request)}},
                    status_code=503,
                    headers=auth_routes.NO_STORE,
                )
            except Exception as exc:
                logger.warning(
                    "retrieval_route_unexpected_error path=%s error=%s",
                    request.url.path, type(exc).__name__,
                )
                return JSONResponse(
                    {"detail": {"code": _unavailable_code(request)}},
                    status_code=503,
                    headers=auth_routes.NO_STORE,
                )
            response.headers.update(auth_routes.NO_STORE)
            return response

        return handle


@dataclass(frozen=True)
class _RetrievalSession:
    engine: Engine
    identity: auth.UserIdentity
    connection: Connection


def create_search_router(cookie_name: str) -> APIRouter:
    router = APIRouter(prefix="/api/courses", tags=["retrieval"], route_class=RetrievalRoute)
    session_cookie = APIKeyCookie(name=cookie_name, scheme_name="SessionCookie", auto_error=False)

    def require_student(
        course_id: UUID, token: Annotated[str | None, Depends(session_cookie)],
    ) -> Iterator[_RetrievalSession]:
        if token is None:
            raise _retrieval_error(401, "AUTH_REQUIRED")
        engine = auth_routes._auth_engine()
        with engine.connect() as connection:
            session = auth_routes.require_authenticated_session(token, engine=engine, connection=connection)
            permissions.require_course_permission(
                session.engine,
                session.identity,
                course_id,
                permissions.CourseAction.VIDEO_PLAY_PUBLISHED,
                connection=connection,
            )
            yield _RetrievalSession(engine=session.engine, identity=session.identity, connection=connection)

    StudentSession = Annotated[_RetrievalSession, Depends(require_student)]

    @router.get(
        "/{course_id}/subtitle-search",
        operation_id="searchCourseSubtitles",
        summary="学生在本课已发布字幕中搜索关键词",
        responses={200: {"headers": _NO_STORE_OPENAPI}, **_READ_ERRORS},
    )
    def search_subtitles(
        course_id: UUID,
        session: StudentSession,
        keyword: Annotated[str, Query(description="搜索关键词；去除首尾空白后必须非空。")],
        page: Annotated[int, Query(ge=1, description="页码，从 1 开始。")] = 1,
        page_size: Annotated[int, Query(ge=1, description="每页条数，默认 20。")] = subtitle_search.DEFAULT_PAGE_SIZE,
    ) -> subtitle_search.SubtitleSearchPage:
        return subtitle_search.search_subtitles(
            session.engine,
            course_id,
            keyword,
            page=page,
            page_size=page_size,
            connection=session.connection,
        )

    @router.get(
        "/{course_id}/videos/{video_id}/subtitle-segments/{segment_id}/context",
        operation_id="readSubtitleContext",
        summary="学生读取命中字幕的前后文",
        responses={200: {"headers": _NO_STORE_OPENAPI}, **_CONTEXT_ERRORS},
    )
    def read_context(
        course_id: UUID,
        video_id: UUID,
        segment_id: UUID,
        session: StudentSession,
    ) -> subtitle_search.SubtitleContext:
        return subtitle_search.get_subtitle_context(
            session.engine, course_id, video_id, segment_id, connection=session.connection,
        )

    return router
