"""同源浏览器的登录、身份查询和退出接口。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import lru_cache
from http.cookies import CookieError, SimpleCookie
import re
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import AfterValidator, BaseModel, Field, SecretStr, StringConstraints
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from app import auth
from app.database import load_settings
from app.engine import EngineUnavailable, get_engine

DEFAULT_COOKIE_NAME = "coursemind_session"
COOKIE_PATH = "/api"
NO_STORE = {"Cache-Control": "no-store"}


class AuthUnavailable(HTTPException):
    """会话数据库引擎不可用时的认证错误。"""

    def __init__(self) -> None:
        super().__init__(503, detail={"code": "AUTH_UNAVAILABLE"}, headers=NO_STORE)


@dataclass(frozen=True)
class AuthenticatedSession:
    identity: auth.UserIdentity
    engine: Engine


def get_auth_cookie_name() -> str:
    name = load_settings().get("AUTH_COOKIE_NAME") or DEFAULT_COOKIE_NAME
    if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
        raise ValueError("AUTH_COOKIE_NAME 必须是有效的 Cookie 名称。")
    try:
        cookie = SimpleCookie()
        cookie[name] = ""
    except CookieError as exc:
        raise ValueError("AUTH_COOKIE_NAME 不能使用 Cookie 保留属性名。") from exc
    return name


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


LoginUsername = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=auth.USERNAME_MAX_LENGTH),
    AfterValidator(auth.normalize_username),
]


class LoginRequest(BaseModel):
    username: LoginUsername
    password: Annotated[SecretStr, Field(min_length=1, max_length=auth.PASSWORD_MAX_LENGTH)]


def _error(status_code: int, code: str) -> HTTPException:
    return HTTPException(status_code, detail={"code": code}, headers=NO_STORE)


@lru_cache(maxsize=1)
def _auth_engine() -> Engine:
    try:
        return get_engine()
    except EngineUnavailable:
        raise AuthUnavailable() from None


def require_authenticated_session(
    token: str | None, *, engine: Engine | None = None, connection: Connection | None = None,
) -> AuthenticatedSession:
    if token is None:
        raise _error(401, "AUTH_REQUIRED")
    resolved_engine = engine if engine is not None else _auth_engine()
    identity = auth.read_session(resolved_engine, token, connection=connection)
    if identity is None:
        raise _error(401, "AUTH_REQUIRED")
    return AuthenticatedSession(identity, resolved_engine)


def require_same_origin(request: Request) -> None:
    """拒绝缺少 Origin 或跨源的同源写操作。"""
    origin = f"{request.url.scheme}://{request.url.netloc}"
    if request.headers.getlist("origin") != [origin]:
        raise _error(403, "ORIGIN_FORBIDDEN")


def build_current_user_dependency(cookie_name: str) -> Callable[..., auth.UserIdentity]:
    """构造从指定会话 Cookie 读取当前身份的 FastAPI 依赖。"""
    SessionToken = Annotated[str | None, Cookie(alias=cookie_name)]

    def require_current_user(token: SessionToken = None) -> auth.UserIdentity:
        return require_authenticated_session(token).identity

    return require_current_user


def create_auth_router(cookie_name: str) -> APIRouter:
    SessionToken = Annotated[str | None, Cookie(alias=cookie_name)]
    require_current_user = build_current_user_dependency(cookie_name)
    router = APIRouter(
        prefix="/api/auth", tags=["auth"], route_class=AuthRequestRoute,
        responses={503: {"model": ErrorResponse, "description": "认证服务暂不可用"}},
    )

    @router.post(
        "/login", dependencies=[Depends(require_same_origin)],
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
            cookie_name, token,
            max_age=int(auth.SESSION_LIFETIME.total_seconds()), path=COOKIE_PATH,
            secure=request.url.scheme == "https", httponly=True, samesite="lax",
        )
        return identity

    @router.get("/me", responses={401: {"model": ErrorResponse, "description": "需要有效的登录会话"}})
    def me(identity: Annotated[auth.UserIdentity, Depends(require_current_user)]) -> auth.UserIdentity:
        return identity

    @router.post(
        "/logout", dependencies=[Depends(require_same_origin)], status_code=204,
        responses={403: {"model": ErrorResponse, "description": "请求来源不符"}},
    )
    def logout(request: Request, response: Response, token: SessionToken = None) -> None:
        if token:
            auth.revoke_session(_auth_engine(), token)
        response.delete_cookie(
            cookie_name, path=COOKIE_PATH, secure=request.url.scheme == "https", httponly=True, samesite="lax",
        )

    return router
