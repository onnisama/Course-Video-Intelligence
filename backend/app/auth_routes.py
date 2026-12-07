"""同源浏览器的登录、身份查询和退出接口。"""

from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, SecretStr, StringConstraints
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app import auth
from app.database import create_database_engine

COOKIE_NAME = "coursemind_session"
COOKIE_PATH = "/api"
NO_STORE = {"Cache-Control": "no-store"}
SessionToken = Annotated[str | None, Cookie(alias=COOKIE_NAME)]


class AuthRequestRoute(APIRoute):
    """认证请求的参数错误不得包含凭据原文。"""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError:
                response = JSONResponse({"detail": {"code": "INVALID_REQUEST"}}, status_code=422)
            except SQLAlchemyError:
                response = JSONResponse({"detail": {"code": "AUTH_UNAVAILABLE"}}, status_code=503)
            response.headers.update(NO_STORE)
            return response

        return handle


class ErrorDetail(BaseModel):
    code: str


class ErrorResponse(BaseModel):
    detail: ErrorDetail


router = APIRouter(
    prefix="/api/auth", tags=["auth"], route_class=AuthRequestRoute,
    responses={503: {"model": ErrorResponse, "description": "认证服务暂不可用"}},
)


class LoginRequest(BaseModel):
    username: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=auth.USERNAME_MAX_LENGTH),
    ]
    password: Annotated[SecretStr, Field(min_length=1, max_length=auth.PASSWORD_MAX_LENGTH)]


def _error(status_code: int, code: str) -> HTTPException:
    return HTTPException(status_code, detail={"code": code}, headers=NO_STORE)


@lru_cache(maxsize=1)
def _auth_engine() -> Engine:
    try:
        return create_database_engine()
    except ValueError:
        raise _error(503, "AUTH_UNAVAILABLE") from None


def _require_same_origin(request: Request) -> None:
    origin = f"{request.url.scheme}://{request.url.netloc}"
    if request.headers.getlist("origin") != [origin]:
        raise _error(403, "ORIGIN_FORBIDDEN")


def require_current_user(token: SessionToken = None) -> auth.UserIdentity:
    if token is None or (identity := auth.read_session(_auth_engine(), token)) is None:
        raise _error(401, "AUTH_REQUIRED")
    return identity


@router.post(
    "/login", dependencies=[Depends(_require_same_origin)],
    responses={
        401: {"model": ErrorResponse, "description": "凭据无效"},
        403: {"model": ErrorResponse, "description": "请求来源不符"},
        422: {"model": ErrorResponse, "description": "请求参数不合法"},
    },
)
def login(data: LoginRequest, request: Request, response: Response) -> auth.UserIdentity:
    session = auth.start_session(_auth_engine(), data.username, data.password.get_secret_value())
    if session is None:
        raise _error(401, "INVALID_CREDENTIALS")

    identity, token = session
    response.set_cookie(
        COOKIE_NAME, token,
        max_age=int(auth.SESSION_LIFETIME.total_seconds()), path=COOKIE_PATH,
        secure=request.url.scheme == "https", httponly=True, samesite="lax",
    )
    return identity


@router.get("/me", responses={401: {"model": ErrorResponse, "description": "需要有效的登录会话"}})
def me(identity: Annotated[auth.UserIdentity, Depends(require_current_user)]) -> auth.UserIdentity:
    return identity


@router.post(
    "/logout", dependencies=[Depends(_require_same_origin)], status_code=204,
    responses={403: {"model": ErrorResponse, "description": "请求来源不符"}},
)
def logout(request: Request, response: Response, token: SessionToken = None) -> None:
    if token:
        auth.revoke_session(_auth_engine(), token)
    response.delete_cookie(
        COOKIE_NAME, path=COOKIE_PATH, secure=request.url.scheme == "https", httponly=True, samesite="lax",
    )
