"""课程的创建、编辑和列表接口。"""

from collections.abc import Awaitable, Callable
from datetime import datetime
from functools import lru_cache
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, StringConstraints
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app import auth, courses, permissions
from app.auth_routes import NO_STORE, build_current_user_dependency, require_same_origin
from app.courses import COURSE_TITLE_MAX_LENGTH, CourseError, CourseRecord
from app.engine import EngineUnavailable, get_engine
from app.permissions import CourseAction


class CourseRequestRoute(APIRoute):
    """课程接口的参数错误和数据库故障统一返回约定的错误结构。"""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError:
                response = JSONResponse({"detail": {"code": "INVALID_REQUEST"}}, status_code=422)
            except SQLAlchemyError:
                response = JSONResponse({"detail": {"code": "COURSE_UNAVAILABLE"}}, status_code=503)
            response.headers.update(NO_STORE)
            return response

        return handle


CourseTitle = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=COURSE_TITLE_MAX_LENGTH),
]


class CourseTitleRequest(BaseModel):
    title: CourseTitle


class CourseResponse(BaseModel):
    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class CourseListItem(CourseResponse):
    role: str


class CourseListResponse(BaseModel):
    items: list[CourseListItem]


class CourseErrorDetail(BaseModel):
    code: str


class CourseErrorResponse(BaseModel):
    detail: CourseErrorDetail


@lru_cache(maxsize=1)
def _course_engine() -> Engine:
    try:
        return get_engine()
    except EngineUnavailable:
        raise _error(503, "COURSE_UNAVAILABLE") from None


def _error(status_code: int, code: str) -> HTTPException:
    return HTTPException(status_code, detail={"code": code}, headers=NO_STORE)


def _course_error(error: CourseError) -> HTTPException:
    return _error(error.status_code, error.code)


def _response(record: CourseRecord) -> CourseResponse:
    return CourseResponse(
        id=record.id, title=record.title, created_at=record.created_at, updated_at=record.updated_at,
    )


def create_course_router(cookie_name: str) -> APIRouter:
    require_current_user = build_current_user_dependency(cookie_name)
    CurrentUser = Annotated[auth.UserIdentity, Depends(require_current_user)]
    router = APIRouter(
        prefix="/api/courses", tags=["courses"], route_class=CourseRequestRoute,
        responses={503: {"model": CourseErrorResponse, "description": "课程服务暂不可用"}},
    )

    @router.get(
        "",
        responses={
            200: {"model": CourseListResponse, "description": "当前账号加入的课程及课程内角色"},
            401: {"model": CourseErrorResponse, "description": "需要有效的登录会话"},
        },
    )
    def list_courses(identity: CurrentUser) -> CourseListResponse:
        listings = courses.list_courses_for_user(_course_engine(), identity.id)
        return CourseListResponse(
            items=[
                CourseListItem(
                    id=item.course.id, title=item.course.title, role=item.role.value,
                    created_at=item.course.created_at, updated_at=item.course.updated_at,
                )
                for item in listings
            ]
        )

    @router.post(
        "", status_code=201, dependencies=[Depends(require_same_origin)],
        responses={
            201: {"model": CourseResponse, "description": "课程创建成功，创建者获得教师角色"},
            401: {"model": CourseErrorResponse, "description": "需要有效的登录会话"},
            403: {"model": CourseErrorResponse, "description": "没有创建课程的权限，或请求来源不符"},
            422: {"model": CourseErrorResponse, "description": "课程名称缺失或不合法"},
        },
    )
    def create_course(data: CourseTitleRequest, identity: CurrentUser) -> CourseResponse:
        engine = _course_engine()
        try:
            course_id = courses.create_course(engine, identity.id, data.title)
            record = courses.get_course(engine, course_id)
        except CourseError as error:
            raise _course_error(error) from None
        return _response(record)

    @router.patch(
        "/{course_id}", dependencies=[Depends(require_same_origin)],
        responses={
            200: {"model": CourseResponse, "description": "课程名称已更新"},
            401: {"model": CourseErrorResponse, "description": "需要有效的登录会话"},
            403: {"model": CourseErrorResponse, "description": "没有该课程的编辑权限，或请求来源不符"},
            404: {"model": CourseErrorResponse, "description": "课程不存在"},
            422: {"model": CourseErrorResponse, "description": "课程 ID 或课程名称不合法"},
        },
    )
    def update_course(course_id: UUID, data: CourseTitleRequest, identity: CurrentUser) -> CourseResponse:
        engine = _course_engine()
        try:
            permissions.require_course_permission(engine, identity, course_id, CourseAction.EDIT_COURSE)
            record = courses.rename_course(engine, course_id, data.title)
        except CourseError as error:
            raise _course_error(error) from None
        return _response(record)

    return router
