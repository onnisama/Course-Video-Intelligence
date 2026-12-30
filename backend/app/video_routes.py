"""课程视频管理、审核预览与学生观看接口。"""

from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
from fastapi.security import APIKeyCookie
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import (
    auth_routes, generation_tasks, generation_worker, permissions, processing_authorization,
    published_content, subtitle_review, video_playback, video_upload, videos,
)
from app.courses import PermissionDenied
from app.generation_notifications import AuraBotNotifier
from app.generation_providers import ExternalProcessor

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


_NO_STORE_OPENAPI = {"Cache-Control": {"schema": {"type": "string", "const": "no-store"}}}
_VIDEO_READ_ERRORS = {
    status: {"model": auth_routes.ErrorResponse, "description": description, "headers": _NO_STORE_OPENAPI}
    for status, description in (
        (401, "需要有效的登录会话"),
        (403, "缺少目标课程的相应视频访问权限"),
        (422, "路径中的 UUID 格式不合法"),
        (503, "视频服务暂不可用"),
    )
}


_CONTENT_LIST_RESPONSES = {
    **_VIDEO_READ_ERRORS,
    200: {"description": "当前视频的全部可见条目或空列表", "headers": _NO_STORE_OPENAPI},
    404: {
        "model": auth_routes.ErrorResponse,
        "description": "视频不存在、不属于目标课程或未发布",
        "headers": _NO_STORE_OPENAPI,
    },
}


_VIDEO_RANGE_HEADER = {
    "description": "字节区间及完整文件大小。",
    "required": True,
    "schema": {"type": "string"},
}
_VIDEO_STREAM_HEADERS = {
    **_NO_STORE_OPENAPI,
    "Accept-Ranges": {"required": True, "schema": {"type": "string", "const": "bytes"}},
    "Content-Length": {"required": True, "schema": {"type": "integer", "format": "int64", "minimum": 1}},
}


_RANGE_OPENAPI = {
    "parameters": [
        {"name": "Range", "in": "header", "required": False, "schema": {"type": "string"}},
    ],
}
_ORIGIN_OPENAPI = {
    "parameters": [{"name": "Origin", "in": "header", "required": True, "schema": {"type": "string"}}],
}
_AUTHORIZATION_ERRORS = {
    **_VIDEO_READ_ERRORS,
    404: {
        "model": auth_routes.ErrorResponse,
        "description": "视频不存在或不属于目标课程",
        "headers": _NO_STORE_OPENAPI,
    },
}
_AUTHORIZATION_WRITE_ERRORS = {
    **_AUTHORIZATION_ERRORS,
    403: {
        "model": auth_routes.ErrorResponse,
        "description": "缺少视频处理权限或写请求来源校验失败",
        "headers": _NO_STORE_OPENAPI,
    },
    422: {
        "model": auth_routes.ErrorResponse,
        "description": "路径或授权参数不合法",
        "headers": _NO_STORE_OPENAPI,
    },
}
_GENERATION_WRITE_ERRORS = {
    **_AUTHORIZATION_WRITE_ERRORS,
    409: {
        "model": auth_routes.ErrorResponse,
        "description": "任务状态、外发授权或原视频不满足生成条件",
        "headers": _NO_STORE_OPENAPI,
    },
}
_MEDIA_RESPONSES = {
    200: {
        "description": "返回完整 MP4",
        "headers": _VIDEO_STREAM_HEADERS,
        "content": {"video/mp4": {}},
    },
    206: {
        "description": "返回请求的单段 MP4 字节",
        "headers": {**_VIDEO_STREAM_HEADERS, "Content-Range": _VIDEO_RANGE_HEADER},
        "content": {"video/mp4": {}},
    },
    404: {
        "model": auth_routes.ErrorResponse,
        "description": "视频不存在、不属于目标课程或当前状态不允许访问",
        "headers": _NO_STORE_OPENAPI,
    },
    416: {
        "model": auth_routes.ErrorResponse,
        "description": "字节范围无法满足",
        "headers": {**_NO_STORE_OPENAPI, "Content-Range": _VIDEO_RANGE_HEADER},
    },
    **_VIDEO_READ_ERRORS,
}


def _video_error(status: int, code: str) -> HTTPException:
    return HTTPException(status, detail={"code": code}, headers=auth_routes.NO_STORE)


def _open_video(storage_key: str | None) -> Iterator[video_playback.VideoMedia]:
    if storage_key is None:
        raise _video_error(404, "VIDEO_NOT_FOUND")
    try:
        with video_playback.open_media(storage_key) as media:
            yield media
    except video_playback.VideoMediaUnavailable:
        raise _video_error(503, "VIDEO_SERVICE_UNAVAILABLE") from None


def _stream_video(request: Request, media: video_playback.VideoMedia) -> StreamingResponse:
    # 播放响应没有缓存校验器，带 If-Range 时按完整文件处理。
    range_header = ",".join(request.headers.getlist("range")) if "if-range" not in request.headers else ""
    return video_playback.stream_media(media, range_header)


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


class GenerationRetryResponse(BaseModel):
    task_id: UUID
    attempt_no: Annotated[int, Field(ge=2)]


class GenerationStartedResponse(BaseModel):
    task_id: UUID
    attempt_no: Literal[1] = 1
    progress: Literal["processing"] = "processing"
    video_status: Literal["draft"] = "draft"


class PublishedCourseVideo(BaseModel):
    video_id: UUID
    title: str
    video_status: Literal["published"]
    duration_seconds: Annotated[float | None, Field(ge=0)]


class PublishedCourseVideoList(BaseModel):
    items: list[PublishedCourseVideo]


class PublishedSubtitlePosition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segment_id: UUID
    start_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]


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


class SubtitleEditDetail(BaseModel):
    code: Literal[
        "FORBIDDEN", "ORIGIN_FORBIDDEN", "VIDEO_NOT_FOUND", "SEGMENT_NOT_FOUND", "CONTENT_NOT_READY",
        "ACCESS_SUSPENSION_NOT_ACKNOWLEDGED", "CONTENT_CONFLICT", "INVALID_REQUEST",
    ]
    current: subtitle_review.Segment | None = None
    video_duration_seconds: Annotated[float | None, Field(ge=0)] = None


class SubtitleEditError(BaseModel):
    detail: SubtitleEditDetail


class CourseVideoRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                raise _video_error(422, "INVALID_REQUEST") from None
            except PermissionDenied:
                raise _video_error(403, "FORBIDDEN") from None
            except (
                processing_authorization.ProcessingAuthorizationError,
                generation_tasks.GenerationError,
                videos.PositionError,
            ) as exc:
                raise _video_error(exc.status_code, exc.code) from None
            except (subtitle_review.EditError, video_upload.VideoUploadError) as exc:
                raise HTTPException(exc.status_code, detail=exc.detail, headers=auth_routes.NO_STORE) from exc
            except published_content.PublishedContentError as exc:
                raise _video_error(exc.status_code, exc.code) from None
            except (auth_routes.AuthUnavailable, SQLAlchemyError):
                raise _video_error(503, "VIDEO_SERVICE_UNAVAILABLE") from None

        return handle


def create_video_router(
    cookie_name: str, *, generation_processor: generation_worker.GenerationProcessor | None = None,
    generation_notifier: AuraBotNotifier | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/courses", tags=["videos"], route_class=CourseVideoRoute)
    session_cookie = APIKeyCookie(name=cookie_name, scheme_name="SessionCookie", auto_error=False)

    def require_session(token: Annotated[str | None, Depends(session_cookie)]) -> auth_routes.AuthenticatedSession:
        return auth_routes.require_authenticated_session(token)

    Session = Annotated[auth_routes.AuthenticatedSession, Depends(require_session)]

    def require_processing_permission(course_id: UUID, session: Session) -> auth_routes.AuthenticatedSession:
        permissions.require_course_permission(
            session.engine, session.identity, course_id, permissions.CourseAction.VIDEO_PROCESS,
        )
        return session

    ProcessingSession = Annotated[auth_routes.AuthenticatedSession, Depends(require_processing_permission)]

    def require_upload_permission(course_id: UUID, session: Session) -> auth_routes.AuthenticatedSession:
        permissions.require_course_permission(
            session.engine, session.identity, course_id, permissions.CourseAction.VIDEO_UPLOAD,
        )
        return session

    def require_published_video_permission(course_id: UUID, session: Session) -> auth_routes.AuthenticatedSession:
        permissions.require_course_permission(
            session.engine, session.identity, course_id, permissions.CourseAction.VIDEO_PLAY_PUBLISHED,
        )
        return session

    PublishedVideoSession = Annotated[
        auth_routes.AuthenticatedSession, Depends(require_published_video_permission),
    ]

    def open_published_video(
        course_id: UUID, video_id: UUID, session: PublishedVideoSession,
    ) -> Iterator[video_playback.VideoMedia]:
        yield from _open_video(videos.published_video_storage_key(session.engine, course_id, video_id))

    def open_preview_video(
        course_id: UUID, video_id: UUID, session: Session,
    ) -> Iterator[video_playback.VideoMedia]:
        permissions.require_course_permission(
            session.engine, session.identity, course_id, permissions.CourseAction.VIDEO_PREVIEW,
        )
        yield from _open_video(videos.preview_video_storage_key(session.engine, course_id, video_id))

    PlaybackMedia = Annotated[video_playback.VideoMedia, Depends(open_published_video, scope="request")]
    PreviewMedia = Annotated[video_playback.VideoMedia, Depends(open_preview_video, scope="request")]

    def require_reviewer(
        course_id: UUID, video_id: UUID, segment_id: UUID, session: Session,
    ) -> auth_routes.AuthenticatedSession:
        subtitle_review.require_reviewer(session.engine, session.identity, course_id, video_id, segment_id)
        return session

    @router.patch(
        "/{course_id}/videos/{video_id}/subtitle-segments/{segment_id}",
        operation_id="editSubtitleSegment",
        summary="教师或助教校对一条字幕的文本或时间",
        dependencies=[Depends(auth_routes.require_same_origin)],
        openapi_extra=_ORIGIN_OPENAPI,
        responses={
            **_VIDEO_READ_ERRORS,
            200: {"headers": _NO_STORE_OPENAPI},
            **{
                status: {"description": description, "model": SubtitleEditError, "headers": _NO_STORE_OPENAPI}
                for status, description in (
                    (403, "请求来源或审核权限校验未通过"),
                    (404, "视频或字幕不存在"),
                    (409, "内容尚未就绪、未同意暂停访问或版本冲突"),
                    (422, "字幕参数或时间范围不合法"),
                )
            },
        },
    )
    def edit_subtitle(
        course_id: UUID, video_id: UUID, segment_id: UUID, edit: subtitle_review.SubtitleEdit,
        session: Annotated[auth_routes.AuthenticatedSession, Depends(require_reviewer)], response: Response,
    ) -> subtitle_review.SubtitleSaved:
        response.headers.update(auth_routes.NO_STORE)
        return subtitle_review.save_subtitle(
            session.engine, course_id, video_id, segment_id, session.identity.id, edit,
        )

    @router.post(
        "/{course_id}/videos",
        operation_id="uploadCourseVideo",
        summary="教师上传课程视频",
        status_code=201,
        dependencies=[Depends(auth_routes.require_same_origin)],
        openapi_extra={
            **_ORIGIN_OPENAPI,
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

    @router.get(
        "/{course_id}/published-videos",
        operation_id="listPublishedCourseVideos",
        summary="学生查看本课已发布视频",
        responses={
            200: {"description": "返回本课已发布视频或空列表", "headers": _NO_STORE_OPENAPI},
            **_VIDEO_READ_ERRORS,
        },
    )
    def list_published(course_id: UUID, response: Response, session: PublishedVideoSession) -> PublishedCourseVideoList:
        rows = videos.list_published_videos(session.engine, course_id)
        response.headers.update(auth_routes.NO_STORE)
        return PublishedCourseVideoList(items=[PublishedCourseVideo.model_validate(row) for row in rows])

    @router.get(
        "/{course_id}/videos/{video_id}/subtitle-segments/{segment_id}/position",
        operation_id="getPublishedSubtitlePosition",
        summary="学生按字幕片段 ID 查询最新可见起点",
        description="仅本课学生可定位已发布视频的已确认字幕。重新发布后返回同一片段的最新起点（秒）。",
        responses={
            **_VIDEO_READ_ERRORS,
            200: {"description": "字幕片段 ID 和最新起点", "headers": _NO_STORE_OPENAPI},
            404: {
                "model": auth_routes.ErrorResponse,
                "description": "视频不可见（VIDEO_NOT_FOUND）或视频内没有可见的指定片段（TARGET_NOT_FOUND）",
                "headers": _NO_STORE_OPENAPI,
            },
            409: {
                "model": auth_routes.ErrorResponse,
                "description": "字幕起点或视频时长无效（INVALID_POSITION）",
                "headers": _NO_STORE_OPENAPI,
            },
        },
    )
    def get_subtitle_position(
        course_id: UUID, video_id: UUID, segment_id: UUID, response: Response, session: PublishedVideoSession,
    ) -> PublishedSubtitlePosition:
        start = videos.published_subtitle_position(session.engine, course_id, video_id, segment_id)
        response.headers.update(auth_routes.NO_STORE)
        return PublishedSubtitlePosition(segment_id=segment_id, start_seconds=start)

    @router.get(
        "/{course_id}/videos/{video_id}/playback",
        operation_id="playPublishedCourseVideo",
        summary="学生播放本课已发布视频",
        response_class=Response,
        openapi_extra=_RANGE_OPENAPI,
        responses=_MEDIA_RESPONSES,
    )
    def play_published(request: Request, media: PlaybackMedia) -> StreamingResponse:
        return _stream_video(request, media)

    @router.get(
        "/{course_id}/videos/{video_id}/subtitle-segments",
        operation_id="listPublishedSubtitleSegments",
        summary="学生读取当前视频的完整已确认字幕",
        responses=_CONTENT_LIST_RESPONSES,
    )
    def list_subtitle_segments(
        course_id: UUID, video_id: UUID, response: Response, session: PublishedVideoSession,
    ) -> published_content.PublishedSubtitleList:
        response.headers.update(auth_routes.NO_STORE)
        return published_content.list_subtitle_segments(session.engine, course_id, video_id)

    @router.get(
        "/{course_id}/videos/{video_id}/chapters",
        operation_id="listPublishedChapters",
        summary="学生读取当前视频的章节目录",
        responses=_CONTENT_LIST_RESPONSES,
    )
    def list_chapters(
        course_id: UUID, video_id: UUID, response: Response, session: PublishedVideoSession,
    ) -> published_content.PublishedChapterList:
        response.headers.update(auth_routes.NO_STORE)
        return published_content.list_chapters(session.engine, course_id, video_id)

    @router.get(
        "/{course_id}/videos/{video_id}/chapters/{chapter_id}/position",
        operation_id="getPublishedChapterPosition",
        summary="学生按章节 ID 查询最新可见起点",
        description="仅本课学生可定位已发布视频的已确认章节。重新发布后返回同一章节的最新起点（秒）。",
        responses={
            **_VIDEO_READ_ERRORS,
            200: {"description": "章节 ID 和最新起点", "headers": _NO_STORE_OPENAPI},
            404: {
                "model": auth_routes.ErrorResponse,
                "description": "视频不可见（VIDEO_NOT_FOUND）或视频内没有可见的指定章节（TARGET_NOT_FOUND）",
                "headers": _NO_STORE_OPENAPI,
            },
            409: {
                "model": auth_routes.ErrorResponse,
                "description": "章节起点或视频时长无效（INVALID_POSITION）",
                "headers": _NO_STORE_OPENAPI,
            },
        },
    )
    def get_chapter_position(
        course_id: UUID, video_id: UUID, chapter_id: UUID, response: Response, session: PublishedVideoSession,
    ) -> published_content.PublishedChapterPosition:
        response.headers.update(auth_routes.NO_STORE)
        return published_content.get_chapter_position(session.engine, course_id, video_id, chapter_id)

    @router.get(
        "/{course_id}/videos/{video_id}/preview",
        operation_id="previewCourseVideo",
        summary="教师和助教预览待审核及已发布视频",
        description="每次请求均校验本课 video:preview 权限、视频归属和状态。预览只读，草稿不开放。",
        response_class=Response,
        openapi_extra=_RANGE_OPENAPI,
        responses=_MEDIA_RESPONSES,
    )
    def preview(request: Request, media: PreviewMedia) -> StreamingResponse:
        return _stream_video(request, media)

    @router.get(
        "/{course_id}/videos/{video_id}/processing-authorization",
        operation_id="getProcessingAuthorization",
        summary="查询本课视频的有效外发授权",
        responses={200: {"headers": _NO_STORE_OPENAPI}, **_AUTHORIZATION_ERRORS},
    )
    def get_authorization(
        course_id: UUID, video_id: UUID, response: Response, session: ProcessingSession,
    ) -> processing_authorization.AuthorizationRecord | processing_authorization.NoAuthorization:
        response.headers.update(auth_routes.NO_STORE)
        return processing_authorization.get_authorization(session.engine, course_id, video_id)

    @router.post(
        "/{course_id}/videos/{video_id}/processing-authorization",
        operation_id="confirmProcessingAuthorization",
        summary="为本课视频确认或续签外发授权",
        status_code=201,
        dependencies=[Depends(auth_routes.require_same_origin)],
        openapi_extra=_ORIGIN_OPENAPI,
        responses={201: {"headers": _NO_STORE_OPENAPI}, **_AUTHORIZATION_WRITE_ERRORS},
    )
    def confirm_authorization(
        course_id: UUID, video_id: UUID, scope: processing_authorization.AuthorizationInput,
        response: Response, session: ProcessingSession,
    ) -> processing_authorization.AuthorizationRecord:
        response.headers.update(auth_routes.NO_STORE)
        return processing_authorization.confirm_authorization(
            session.engine, course_id, video_id, session.identity.id, scope,
        )

    @router.delete(
        "/{course_id}/videos/{video_id}/processing-authorization",
        operation_id="revokeProcessingAuthorization",
        summary="撤销本课视频的外发授权",
        status_code=204,
        response_class=Response,
        dependencies=[Depends(auth_routes.require_same_origin)],
        openapi_extra=_ORIGIN_OPENAPI,
        responses={204: {"headers": _NO_STORE_OPENAPI}, **_AUTHORIZATION_WRITE_ERRORS},
    )
    def revoke_authorization(
        course_id: UUID, video_id: UUID, session: ProcessingSession,
    ) -> Response:
        processing_authorization.revoke_authorization(session.engine, course_id, video_id, session.identity.id)
        return Response(status_code=204, headers=auth_routes.NO_STORE)

    def enqueue_generation(
        course_id: UUID, video_id: UUID, session: auth_routes.AuthenticatedSession,
        background: BackgroundTasks, *, retry: bool,
    ) -> generation_tasks.GenerationRequest:
        accepted = generation_tasks.admit_generation(
            session.engine, course_id, video_id, retry=retry, processor_ready=generation_processor is not None,
            require_recipients=(
                generation_processor.require_recipients if isinstance(generation_processor, ExternalProcessor) else None
            ),
        )
        if generation_processor is not None:
            background.add_task(
                generation_worker.dispatch, session.engine, accepted, generation_processor, generation_notifier,
            )
        return accepted

    @router.get(
        "/{course_id}/videos/{video_id}/generation",
        operation_id="getCourseVideoGeneration",
        summary="查询本课视频当前生成进度",
        responses={200: {"headers": _NO_STORE_OPENAPI}, **_AUTHORIZATION_ERRORS},
    )
    def generation_status(
        course_id: UUID, video_id: UUID, response: Response, session: ProcessingSession,
    ) -> generation_tasks.GenerationStatus:
        response.headers.update(auth_routes.NO_STORE)
        return generation_tasks.read_status(session.engine, course_id, video_id)

    @router.post(
        "/{course_id}/videos/{video_id}/generation",
        operation_id="startCourseVideoGeneration",
        summary="受理草稿视频的首次生成",
        status_code=202,
        dependencies=[Depends(auth_routes.require_same_origin)],
        openapi_extra=_ORIGIN_OPENAPI,
        responses={202: {"headers": _NO_STORE_OPENAPI}, **_GENERATION_WRITE_ERRORS},
    )
    def start_generation(
        course_id: UUID, video_id: UUID, response: Response, session: ProcessingSession, background: BackgroundTasks,
    ) -> GenerationStartedResponse:
        accepted = enqueue_generation(course_id, video_id, session, background, retry=False)
        response.headers.update(auth_routes.NO_STORE)
        return GenerationStartedResponse(task_id=accepted.task_id)

    @router.post(
        "/{course_id}/videos/{video_id}/generation/retry",
        operation_id="retryCourseVideoGeneration",
        summary="使用原视频重试失败的生成任务",
        status_code=202,
        dependencies=[Depends(auth_routes.require_same_origin)],
        openapi_extra=_ORIGIN_OPENAPI,
        responses={202: {"headers": _NO_STORE_OPENAPI}, **_GENERATION_WRITE_ERRORS},
    )
    def retry_generation(
        course_id: UUID, video_id: UUID, response: Response, session: ProcessingSession, background: BackgroundTasks,
    ) -> GenerationRetryResponse:
        accepted = enqueue_generation(course_id, video_id, session, background, retry=True)
        response.headers.update(auth_routes.NO_STORE)
        return GenerationRetryResponse(task_id=accepted.task_id, attempt_no=accepted.attempt_no)

    return router
