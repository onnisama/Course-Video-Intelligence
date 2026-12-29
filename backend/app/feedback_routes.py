"""课程错误反馈提交、列表查询与处理路由（#19）。"""

from collections.abc import Awaitable, Callable
import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.security import APIKeyCookie
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import auth_routes, error_feedback, permissions
from app.courses import PermissionDenied
from app.engine import EngineUnavailable

logger = logging.getLogger(__name__)

_NO_STORE_OPENAPI = {"Cache-Control": {"schema": {"type": "string", "const": "no-store"}}}
_ORIGIN_OPENAPI = {
    "parameters": [{"name": "Origin", "in": "header", "required": True, "schema": {"type": "string"}}],
}
_READ_ERRORS = {
    401: {"model": error_feedback.FeedbackErrorResponse, "description": "需要有效的登录会话", "headers": _NO_STORE_OPENAPI},
    403: {"model": error_feedback.FeedbackErrorResponse, "description": "缺少目标课程审核权限", "headers": _NO_STORE_OPENAPI},
    422: {"model": error_feedback.FeedbackErrorResponse, "description": "请求路径或查询参数不合法", "headers": _NO_STORE_OPENAPI},
    503: {"model": error_feedback.FeedbackErrorResponse, "description": "课程或数据库服务暂不可用", "headers": _NO_STORE_OPENAPI},
}
_SUBMIT_ERRORS = {
    401: {"model": error_feedback.FeedbackErrorResponse, "description": "需要有效的登录会话", "headers": _NO_STORE_OPENAPI},
    403: {"model": error_feedback.FeedbackErrorResponse, "description": "缺少本课学生反馈权限或来源不符", "headers": _NO_STORE_OPENAPI},
    404: {"model": error_feedback.FeedbackErrorResponse, "description": "目标内容不存在或不属于本课", "headers": _NO_STORE_OPENAPI},
    409: {"model": error_feedback.FeedbackErrorResponse, "description": "目标内容未发布或已存在未处理反馈", "headers": _NO_STORE_OPENAPI},
    422: {"model": error_feedback.FeedbackErrorResponse, "description": "请求路径或正文参数不合法", "headers": _NO_STORE_OPENAPI},
    503: {"model": error_feedback.FeedbackErrorResponse, "description": "课程或数据库服务暂不可用", "headers": _NO_STORE_OPENAPI},
}
_HANDLE_ERRORS = {
    401: {"model": error_feedback.FeedbackErrorResponse, "description": "需要有效的登录会话", "headers": _NO_STORE_OPENAPI},
    403: {"model": error_feedback.FeedbackErrorResponse, "description": "缺少目标课程审核权限或来源不符", "headers": _NO_STORE_OPENAPI},
    404: {"model": error_feedback.FeedbackErrorResponse, "description": "反馈不存在或不属于本课", "headers": _NO_STORE_OPENAPI},
    422: {"model": error_feedback.FeedbackErrorResponse, "description": "请求路径或正文参数不合法", "headers": _NO_STORE_OPENAPI},
    503: {"model": error_feedback.FeedbackErrorResponse, "description": "课程或数据库服务暂不可用", "headers": _NO_STORE_OPENAPI},
}


def _feedback_error(status_code: int, code: str) -> HTTPException:
    return HTTPException(status_code, detail={"code": code}, headers=auth_routes.NO_STORE)


class FeedbackRoute(APIRoute):
    """统一将反馈接口参数错误、领域异常与数据库异常转为稳定结构并禁缓存。"""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError:
                raise _feedback_error(422, "INVALID_REQUEST") from None
            except PermissionDenied:
                raise _feedback_error(403, "FORBIDDEN") from None
            except error_feedback.FeedbackError as exc:
                raise HTTPException(exc.status_code, detail=exc.detail, headers=auth_routes.NO_STORE) from exc
            except (auth_routes.AuthUnavailable, EngineUnavailable, SQLAlchemyError):
                raise _feedback_error(503, "COURSE_UNAVAILABLE") from None
            except StarletteHTTPException as exc:
                headers = {**(exc.headers or {}), **auth_routes.NO_STORE}
                raise HTTPException(exc.status_code, detail=exc.detail, headers=headers) from exc
            except Exception as exc:
                logger.warning("feedback_route_unexpected_error path=%s error=%s", request.url.path, type(exc).__name__)
                return JSONResponse(
                    {"detail": {"code": "COURSE_UNAVAILABLE"}},
                    status_code=503,
                    headers=auth_routes.NO_STORE,
                )
            response.headers.update(auth_routes.NO_STORE)
            return response

        return handle


def create_feedback_router(cookie_name: str) -> APIRouter:
    router = APIRouter(prefix="/api/courses", tags=["feedback"], route_class=FeedbackRoute)
    session_cookie = APIKeyCookie(name=cookie_name, scheme_name="SessionCookie", auto_error=False)

    def require_session(token: Annotated[str | None, Depends(session_cookie)]) -> auth_routes.AuthenticatedSession:
        return auth_routes.require_authenticated_session(token)

    Session = Annotated[auth_routes.AuthenticatedSession, Depends(require_session)]

    def require_submitter(course_id: UUID, session: Session) -> auth_routes.AuthenticatedSession:
        error_feedback.require_feedback_permission(
            session.engine,
            session.identity,
            course_id,
            permissions.CourseAction.FEEDBACK_SUBMIT,
        )
        return session

    def require_reviewer(course_id: UUID, session: Session) -> auth_routes.AuthenticatedSession:
        error_feedback.require_feedback_permission(
            session.engine,
            session.identity,
            course_id,
            permissions.CourseAction.CONTENT_REVIEW,
        )
        return session

    def require_handler(course_id: UUID, feedback_id: UUID, session: Session) -> auth_routes.AuthenticatedSession:
        error_feedback.require_feedback_permission(
            session.engine,
            session.identity,
            course_id,
            permissions.CourseAction.CONTENT_REVIEW,
            feedback_id=feedback_id,
        )
        return session

    SubmitterSession = Annotated[auth_routes.AuthenticatedSession, Depends(require_submitter)]
    ReviewerSession = Annotated[auth_routes.AuthenticatedSession, Depends(require_reviewer)]
    HandlerSession = Annotated[auth_routes.AuthenticatedSession, Depends(require_handler)]

    @router.post(
        "/{course_id}/feedback",
        operation_id="submitCourseFeedback",
        summary="学生对已发布字幕片段或章节提交错误反馈",
        status_code=201,
        dependencies=[Depends(auth_routes.require_same_origin)],
        openapi_extra=_ORIGIN_OPENAPI,
        responses={201: {"headers": _NO_STORE_OPENAPI}, **_SUBMIT_ERRORS},
    )
    def submit_feedback(
        course_id: UUID,
        payload: error_feedback.FeedbackCreateInput,
        session: SubmitterSession,
    ) -> error_feedback.FeedbackCreatedResponse:
        return error_feedback.submit_feedback(
            session.engine,
            course_id,
            session.identity.id,
            payload,
        )

    @router.get(
        "/{course_id}/feedback",
        operation_id="listCourseFeedback",
        summary="教师或助教分页查询本课错误反馈列表",
        responses={200: {"headers": _NO_STORE_OPENAPI}, **_READ_ERRORS},
    )
    def list_feedback(
        course_id: UUID,
        session: ReviewerSession,
        status: error_feedback.FeedbackStatusFilter = "pending",
        target_type: error_feedback.FeedbackTargetType | None = None,
        video_id: UUID | None = None,
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> error_feedback.FeedbackListResponse:
        return error_feedback.list_course_feedback(
            session.engine,
            course_id,
            status=status,
            target_type=target_type,
            video_id=video_id,
            page=page,
            page_size=page_size,
        )

    @router.patch(
        "/{course_id}/feedback/{feedback_id}",
        operation_id="handleCourseFeedback",
        summary="教师或助教将错误反馈标记为已处理",
        dependencies=[Depends(auth_routes.require_same_origin)],
        openapi_extra=_ORIGIN_OPENAPI,
        responses={200: {"headers": _NO_STORE_OPENAPI}, **_HANDLE_ERRORS},
    )
    def handle_feedback(
        course_id: UUID,
        feedback_id: UUID,
        payload: error_feedback.FeedbackHandleInput,
        session: HandlerSession,
    ) -> error_feedback.FeedbackHandledResponse:
        del payload
        return error_feedback.handle_feedback(
            session.engine,
            course_id,
            feedback_id,
            session.identity.id,
        )

    return router
