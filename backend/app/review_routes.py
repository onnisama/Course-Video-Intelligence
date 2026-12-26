"""课程视频审核读稿、章节修订、批量确认、提交审核与教师发布路由（#17、#18）。"""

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

from app import auth_routes, content_review, permissions
from app.courses import PermissionDenied

logger = logging.getLogger(__name__)

_NO_STORE_OPENAPI = {"Cache-Control": {"schema": {"type": "string", "const": "no-store"}}}
_ORIGIN_OPENAPI = {
    "parameters": [{"name": "Origin", "in": "header", "required": True, "schema": {"type": "string"}}],
}
_READ_ERRORS = {
    401: {"model": content_review.ReviewErrorResponse, "description": "需要有效的登录会话", "headers": _NO_STORE_OPENAPI},
    403: {"model": content_review.ReviewErrorResponse, "description": "缺少目标课程审核权限", "headers": _NO_STORE_OPENAPI},
    404: {"model": content_review.ReviewErrorResponse, "description": "视频不存在", "headers": _NO_STORE_OPENAPI},
    409: {"model": content_review.ReviewErrorResponse, "description": "视频尚未就绪", "headers": _NO_STORE_OPENAPI},
    422: {"model": content_review.ReviewErrorResponse, "description": "请求路径或分页参数不合法", "headers": _NO_STORE_OPENAPI},
    503: {"model": content_review.ReviewErrorResponse, "description": "审核或数据库服务暂不可用", "headers": _NO_STORE_OPENAPI},
}
_WRITE_ERRORS = {
    **_READ_ERRORS,
    403: {"model": content_review.ReviewErrorResponse, "description": "缺少目标课程审核/发布权限或来源不符", "headers": _NO_STORE_OPENAPI},
    404: {"model": content_review.ReviewErrorResponse, "description": "视频或目标内容不存在", "headers": _NO_STORE_OPENAPI},
    409: {"model": content_review.ReviewErrorResponse, "description": "视频状态、确认条件或版本不满足", "headers": _NO_STORE_OPENAPI},
    422: {"model": content_review.ReviewErrorResponse, "description": "请求路径或正文参数不合法", "headers": _NO_STORE_OPENAPI},
}


def _review_error(status_code: int, code: str) -> HTTPException:
    return HTTPException(status_code, detail={"code": code}, headers=auth_routes.NO_STORE)


class ReviewRoute(APIRoute):
    """统一将审核接口参数错误、领域异常与数据库异常转为稳定结构并禁缓存。"""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError:
                raise _review_error(422, "INVALID_REQUEST") from None
            except PermissionDenied:
                raise _review_error(403, "FORBIDDEN") from None
            except content_review.ReviewError as exc:
                raise HTTPException(exc.status_code, detail=exc.detail, headers=auth_routes.NO_STORE) from exc
            except (auth_routes.AuthUnavailable, SQLAlchemyError):
                raise _review_error(503, "VIDEO_SERVICE_UNAVAILABLE") from None
            except StarletteHTTPException as exc:
                headers = {**(exc.headers or {}), **auth_routes.NO_STORE}
                raise HTTPException(exc.status_code, detail=exc.detail, headers=headers) from exc
            except Exception as exc:
                logger.warning("review_route_unexpected_error path=%s error=%s", request.url.path, type(exc).__name__)
                return JSONResponse(
                    {"detail": {"code": "VIDEO_SERVICE_UNAVAILABLE"}},
                    status_code=503,
                    headers=auth_routes.NO_STORE,
                )
            response.headers.update(auth_routes.NO_STORE)
            return response

        return handle


def create_review_router(cookie_name: str) -> APIRouter:
    router = APIRouter(prefix="/api/courses", tags=["review"], route_class=ReviewRoute)
    session_cookie = APIKeyCookie(name=cookie_name, scheme_name="SessionCookie", auto_error=False)

    def require_session(token: Annotated[str | None, Depends(session_cookie)]) -> auth_routes.AuthenticatedSession:
        return auth_routes.require_authenticated_session(token)

    Session = Annotated[auth_routes.AuthenticatedSession, Depends(require_session)]

    def require_reviewer(
        course_id: UUID, video_id: UUID, session: Session,
    ) -> auth_routes.AuthenticatedSession:
        content_review.require_review_permission(
            session.engine,
            session.identity,
            course_id,
            permissions.CourseAction.CONTENT_REVIEW,
            video_id=video_id,
        )
        return session

    def require_chapter_reviewer(
        course_id: UUID, video_id: UUID, chapter_id: UUID, session: Session,
    ) -> auth_routes.AuthenticatedSession:
        content_review.require_review_permission(
            session.engine,
            session.identity,
            course_id,
            permissions.CourseAction.CONTENT_REVIEW,
            video_id=video_id,
            target_id=chapter_id,
        )
        return session

    def require_publisher(
        course_id: UUID, video_id: UUID, session: Session,
    ) -> auth_routes.AuthenticatedSession:
        content_review.require_review_permission(
            session.engine,
            session.identity,
            course_id,
            permissions.CourseAction.CONTENT_PUBLISH,
            video_id=video_id,
        )
        return session

    ReviewerSession = Annotated[auth_routes.AuthenticatedSession, Depends(require_reviewer)]
    ChapterReviewerSession = Annotated[auth_routes.AuthenticatedSession, Depends(require_chapter_reviewer)]
    PublisherSession = Annotated[auth_routes.AuthenticatedSession, Depends(require_publisher)]

    @router.get(
        "/{course_id}/videos/{video_id}/review",
        operation_id="getCourseVideoReview",
        summary="教师或助教读取课程视频审核稿",
        responses={200: {"headers": _NO_STORE_OPENAPI}, **_READ_ERRORS},
    )
    def get_review(
        course_id: UUID,
        video_id: UUID,
        session: ReviewerSession,
        segment_page: Annotated[int, Query(ge=1)] = 1,
        chapter_page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> content_review.ReviewPageResponse:
        return content_review.get_video_review(
            session.engine,
            course_id,
            video_id,
            segment_page=segment_page,
            chapter_page=chapter_page,
            page_size=page_size,
        )

    @router.patch(
        "/{course_id}/videos/{video_id}/chapters/{chapter_id}",
        operation_id="editCourseVideoChapter",
        summary="教师或助教修订章节标题、时间范围与摘要",
        dependencies=[Depends(auth_routes.require_same_origin)],
        openapi_extra=_ORIGIN_OPENAPI,
        responses={200: {"headers": _NO_STORE_OPENAPI}, **_WRITE_ERRORS},
    )
    def edit_chapter(
        course_id: UUID,
        video_id: UUID,
        chapter_id: UUID,
        edit: content_review.ChapterEditInput,
        session: ChapterReviewerSession,
    ) -> content_review.ChapterSavedResponse:
        return content_review.edit_chapter(
            session.engine,
            course_id,
            video_id,
            chapter_id,
            session.identity.id,
            edit,
        )

    @router.post(
        "/{course_id}/videos/{video_id}/review/confirmations",
        operation_id="confirmCourseVideoReview",
        summary="教师或助教单项、勾选或全部确认字幕或章节",
        dependencies=[Depends(auth_routes.require_same_origin)],
        openapi_extra=_ORIGIN_OPENAPI,
        responses={200: {"headers": _NO_STORE_OPENAPI}, **_WRITE_ERRORS},
    )
    def confirm_review(
        course_id: UUID,
        video_id: UUID,
        payload: content_review.ReviewConfirmInput,
        session: ReviewerSession,
    ) -> content_review.ReviewConfirmResponse:
        return content_review.confirm_review_items(
            session.engine,
            course_id,
            video_id,
            session.identity.id,
            payload,
        )

    @router.post(
        "/{course_id}/videos/{video_id}/review/submissions",
        operation_id="submitCourseVideoReview",
        summary="助教或教师提交审核记录",
        status_code=201,
        dependencies=[Depends(auth_routes.require_same_origin)],
        openapi_extra=_ORIGIN_OPENAPI,
        responses={201: {"headers": _NO_STORE_OPENAPI}, **_WRITE_ERRORS},
    )
    def submit_review(
        course_id: UUID,
        video_id: UUID,
        session: ReviewerSession,
    ) -> content_review.ReviewSubmissionResponse:
        return content_review.submit_review(
            session.engine,
            course_id,
            video_id,
            session.identity.id,
        )

    @router.post(
        "/{course_id}/videos/{video_id}/publication",
        operation_id="publishCourseVideo",
        summary="教师审核确认后发布或重新发布课程视频",
        dependencies=[Depends(auth_routes.require_same_origin)],
        openapi_extra=_ORIGIN_OPENAPI,
        responses={200: {"headers": _NO_STORE_OPENAPI}, **_WRITE_ERRORS},
    )
    def publish_video(
        course_id: UUID,
        video_id: UUID,
        session: PublisherSession,
    ) -> content_review.VideoPublicationResponse:
        return content_review.publish_video(
            session.engine,
            course_id,
            video_id,
            session.identity.id,
        )

    return router
