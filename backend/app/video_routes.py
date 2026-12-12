"""课程视频上传与已上传记录查询接口。"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.security import APIKeyCookie
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import auth_routes, permissions, video_upload, videos
from app.courses import PermissionDenied

_UPLOAD_BODY = {
    "required": True,
    "content": {
        "multipart/form-data": {
            "schema": {
                "type": "object",
                "required": ["file"],
                "properties": {
                    "file": {"type": "string", "format": "binary"},
                    "title": {"type": "string"},
                },
            },
            "encoding": {"file": {"contentType": "*/*"}},
        },
    },
}


class VideoSummary(BaseModel):
    video_id: UUID
    course_id: UUID
    title: str
    original_filename: str
    uploaded_at: datetime
    video_status: Literal["draft", "pending_review", "published"]

    @field_validator("uploaded_at")
    @classmethod
    def normalize_uploaded_at(cls, value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class VideoUploadResponse(VideoSummary):
    video_status: Literal["draft"]


class VideoListResponse(BaseModel):
    items: list[VideoSummary]


class VideoTooLargeDetail(BaseModel):
    code: Literal["VIDEO_TOO_LARGE"]
    max_size_bytes: Annotated[int, Field(ge=1)]


class VideoTooLargeResponse(BaseModel):
    detail: VideoTooLargeDetail


class UnsupportedVideoFormatDetail(BaseModel):
    code: Literal["UNSUPPORTED_VIDEO_FORMAT"]
    supported_formats: Annotated[list[str], Field(min_length=1)]


class UnsupportedVideoFormatResponse(BaseModel):
    detail: UnsupportedVideoFormatDetail


class CourseVideoRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(422, detail={"code": "INVALID_REQUEST"}) from None
            except PermissionDenied:
                raise HTTPException(403, detail={"code": "FORBIDDEN"}) from None
            except video_upload.VideoUploadError as exc:
                raise HTTPException(exc.status_code, detail=exc.detail) from exc
            except (auth_routes.AuthUnavailable, SQLAlchemyError):
                raise HTTPException(503, detail={"code": "VIDEO_SERVICE_UNAVAILABLE"}) from None

        return handle


def create_video_router(cookie_name: str) -> APIRouter:
    router = APIRouter(prefix="/api/courses", tags=["videos"], route_class=CourseVideoRoute)
    session_cookie = APIKeyCookie(name=cookie_name, scheme_name="SessionCookie", auto_error=False)

    def require_session(token: Annotated[str | None, Depends(session_cookie)]) -> auth_routes.AuthenticatedSession:
        return auth_routes.require_authenticated_session(token)

    Session = Annotated[auth_routes.AuthenticatedSession, Depends(require_session)]

    def require_upload_permission(course_id: UUID, session: Session) -> auth_routes.AuthenticatedSession:
        permissions.require_course_permission(
            session.engine, session.identity, course_id, permissions.CourseAction.VIDEO_UPLOAD,
        )
        return session

    @router.post(
        "/{course_id}/videos",
        operation_id="uploadCourseVideo",
        summary="教师上传课程视频",
        status_code=201,
        dependencies=[Depends(auth_routes.require_same_origin)],
        openapi_extra={
            "parameters": [{"name": "Origin", "in": "header", "required": True, "schema": {"type": "string"}}],
            "requestBody": _UPLOAD_BODY,
        },
        responses={
            401: {"model": auth_routes.ErrorResponse, "description": "需要有效的登录会话"},
            403: {"model": auth_routes.ErrorResponse, "description": "请求来源或课程上传权限校验未通过"},
            413: {"model": VideoTooLargeResponse, "description": "超过单文件上限"},
            415: {"model": UnsupportedVideoFormatResponse, "description": "文件格式不受支持"},
            422: {"model": auth_routes.ErrorResponse, "description": "请求参数或文件不合法"},
            503: {"model": auth_routes.ErrorResponse, "description": "视频上传服务暂不可用"},
        },
    )
    async def upload(
        course_id: UUID,
        request: Request,
        session: Annotated[auth_routes.AuthenticatedSession, Depends(require_upload_permission)],
        idempotency_key: Annotated[
            str | None, Header(alias="Idempotency-Key", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"),
        ] = None,
    ) -> VideoUploadResponse:
        # 依赖校验通过后再解析表单，避免为无权限的请求暂存文件。
        try:
            form = await request.form(max_files=1)
        except StarletteHTTPException as exc:
            if exc.status_code != 400:
                raise
            raise HTTPException(422, detail={"code": "INVALID_REQUEST"}) from None
        except OSError:
            raise HTTPException(503, detail={"code": "VIDEO_SERVICE_UNAVAILABLE"}) from None

        try:
            file = form.get("file")
            title = form.get("title", "")
            if not isinstance(file, UploadFile) or not file.filename or not isinstance(title, str) or "\x00" in title:
                raise HTTPException(422, detail={"code": "INVALID_REQUEST"})

            record = await run_in_threadpool(
                video_upload.save_course_video, session.engine, course_id, session.identity.id,
                original_filename=file.filename, source=file.file, title=title, idempotency_key=idempotency_key,
            )
            return VideoUploadResponse.model_validate(record)
        finally:
            await form.close()

    @router.get(
        "/{course_id}/videos",
        operation_id="listUploadedCourseVideos",
        summary="查看本课已上传的视频",
        responses={
            200: {
                "description": "返回本课上传记录或空列表",
                "headers": {"Cache-Control": {"schema": {"type": "string", "const": "no-store"}}},
            },
            401: {"model": auth_routes.ErrorResponse, "description": "需要有效的登录会话"},
            403: {"model": auth_routes.ErrorResponse, "description": "缺少目标课程的查看权限"},
            422: {"model": auth_routes.ErrorResponse, "description": "课程 ID 格式不合法"},
            503: {"model": auth_routes.ErrorResponse, "description": "视频查询服务暂不可用"},
        },
    )
    def list_uploaded(course_id: UUID, response: Response, session: Session) -> VideoListResponse:
        permissions.require_course_permission(
            session.engine, session.identity, course_id, permissions.CourseAction.VIDEO_VIEW_UPLOADED,
        )
        rows = videos.list_uploaded_videos(session.engine, course_id)
        response.headers.update(auth_routes.NO_STORE)
        return VideoListResponse(items=[VideoSummary.model_validate(row) for row in rows])

    return router
