"""课程成员管理接口。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app import auth, course_members, courses, permissions
from app.auth_routes import ErrorResponse, NO_STORE, build_current_user_dependency, require_same_origin
from app.courses import CourseRole
from app.engine import EngineUnavailable, get_engine
from app.permissions import CourseAction


class CourseMemberRequestRoute(APIRoute):
    """成员接口的参数错误和数据库错误使用稳定错误码，并禁止缓存响应。"""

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


class CourseMemberResponse(BaseModel):
    user_id: UUID
    username: str = Field(max_length=128)
    role: CourseRole
    created_at: datetime
    updated_at: datetime


class CourseMemberListResponse(BaseModel):
    items: list[CourseMemberResponse]


class GrantCourseMemberRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    role: Literal["student", "ta"]


@dataclass(frozen=True)
class _MemberAccess:
    engine: Engine
    identity: auth.UserIdentity


ORIGIN_OPENAPI = {
    "parameters": [
        {
            "name": "Origin",
            "in": "header",
            "required": True,
            "description": "由浏览器设置，值为同源前端入口的协议、主机和端口。",
            "schema": {"type": "string"},
        }
    ]
}


def _error(status_code: int, code: str) -> HTTPException:
    return HTTPException(status_code, detail={"code": code}, headers=NO_STORE)


def _course_error(error: courses.CourseError) -> HTTPException:
    return _error(error.status_code, error.code)


def _course_member_engine() -> Engine:
    try:
        return get_engine()
    except EngineUnavailable:
        raise _error(503, "COURSE_UNAVAILABLE") from None


def _authorized_engine(identity: auth.UserIdentity, course_id: UUID) -> Engine:
    engine = _course_member_engine()
    try:
        permissions.require_course_permission(
            engine, identity, course_id, CourseAction.MANAGE_MEMBERS,
        )
    except courses.CourseError as error:
        raise _course_error(error) from None
    return engine


def _member_response(record: course_members.CourseMemberRecord) -> CourseMemberResponse:
    return CourseMemberResponse(
        user_id=record.user_id,
        username=record.username,
        role=record.role,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def create_course_member_router(cookie_name: str) -> APIRouter:
    require_current_user = build_current_user_dependency(cookie_name)
    SessionToken = Annotated[str | None, Cookie(alias=cookie_name)]

    def require_course_member_user(token: SessionToken = None) -> auth.UserIdentity:
        try:
            return require_current_user(token)
        except HTTPException as error:
            if error.status_code == 503:
                raise _error(503, "COURSE_UNAVAILABLE") from None
            raise

    CurrentUser = Annotated[auth.UserIdentity, Depends(require_course_member_user)]

    def require_member_access(course_id: UUID, identity: CurrentUser) -> _MemberAccess:
        return _MemberAccess(engine=_authorized_engine(identity, course_id), identity=identity)

    MemberAccess = Annotated[_MemberAccess, Depends(require_member_access)]

    router = APIRouter(
        prefix="/api/courses",
        tags=["course-members"],
        route_class=CourseMemberRequestRoute,
        responses={503: {"model": ErrorResponse, "description": "课程服务暂不可用"}},
    )

    @router.get(
        "/{course_id}/members",
        operation_id="listCourseMembers",
        summary="列出课程成员",
        response_model=CourseMemberListResponse,
        responses={
            401: {"model": ErrorResponse, "description": "需要有效的登录会话"},
            403: {"model": ErrorResponse, "description": "无成员管理权限或课程不存在"},
            422: {"model": ErrorResponse, "description": "请求参数不合法"},
            503: {"model": ErrorResponse, "description": "课程服务暂不可用"},
        },
    )
    def list_members(
        course_id: UUID,
        access: MemberAccess,
    ) -> CourseMemberListResponse:
        return CourseMemberListResponse(
            items=[
                _member_response(record)
                for record in course_members.list_course_members(access.engine, course_id)
            ]
        )

    @router.get(
        "/{course_id}/members/lookup",
        operation_id="lookupCourseMemberAccount",
        summary="按账号名精确查询可添加成员",
        response_model=auth.UserIdentity,
        responses={
            401: {"model": ErrorResponse, "description": "需要有效的登录会话"},
            403: {"model": ErrorResponse, "description": "无成员管理权限或课程不存在"},
            404: {"model": ErrorResponse, "description": "账号不存在或已停用"},
            422: {"model": ErrorResponse, "description": "请求参数不合法"},
            503: {"model": ErrorResponse, "description": "课程服务暂不可用"},
        },
    )
    def lookup_account(
        course_id: UUID,
        username: Annotated[str, Query(description="去除首尾空白后长度为 1 到 128 的账号名")],
        access: MemberAccess,
    ) -> auth.UserIdentity:
        try:
            return course_members.lookup_active_user_by_username(access.engine, username)
        except ValueError:
            raise _error(422, "INVALID_REQUEST") from None
        except courses.CourseError as error:
            raise _course_error(error) from None

    @router.post(
        "/{course_id}/members",
        operation_id="grantCourseMember",
        summary="授予或调整课程成员角色",
        status_code=201,
        response_model=CourseMemberResponse,
        dependencies=[Depends(require_same_origin)],
        openapi_extra=ORIGIN_OPENAPI,
        responses={
            200: {"model": CourseMemberResponse, "description": "已有成员的角色已更新"},
            401: {"model": ErrorResponse, "description": "需要有效的登录会话"},
            403: {"model": ErrorResponse, "description": "请求来源不符或无成员管理权限"},
            404: {"model": ErrorResponse, "description": "账号不存在或已停用"},
            409: {"model": ErrorResponse, "description": "教师角色不能通过成员管理修改"},
            422: {"model": ErrorResponse, "description": "请求参数不合法"},
            503: {"model": ErrorResponse, "description": "课程服务暂不可用"},
        },
    )
    def grant_member(
        course_id: UUID,
        data: GrantCourseMemberRequest,
        response: Response,
        access: MemberAccess,
    ) -> CourseMemberResponse:
        try:
            mutation = course_members.grant_course_member(
                access.engine, course_id, data.user_id, CourseRole(data.role), access.identity.id,
            )
        except courses.CourseError as error:
            raise _course_error(error) from None
        response.status_code = 201 if mutation.created else 200
        return _member_response(mutation.member)

    @router.delete(
        "/{course_id}/members/{user_id}",
        operation_id="revokeCourseMember",
        summary="撤销课程成员权限",
        status_code=204,
        dependencies=[Depends(require_same_origin)],
        openapi_extra=ORIGIN_OPENAPI,
        responses={
            401: {"model": ErrorResponse, "description": "需要有效的登录会话"},
            403: {"model": ErrorResponse, "description": "请求来源不符或无成员管理权限"},
            404: {"model": ErrorResponse, "description": "目标账号不是该课程成员"},
            409: {"model": ErrorResponse, "description": "教师角色不能撤销"},
            422: {"model": ErrorResponse, "description": "请求参数不合法"},
            503: {"model": ErrorResponse, "description": "课程服务暂不可用"},
        },
    )
    def revoke_member(
        course_id: UUID,
        user_id: UUID,
        access: MemberAccess,
    ) -> Response:
        try:
            course_members.revoke_course_member(access.engine, course_id, user_id)
        except courses.CourseError as error:
            raise _course_error(error) from None
        return Response(status_code=204)

    return router
