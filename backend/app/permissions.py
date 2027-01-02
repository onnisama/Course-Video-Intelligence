"""课程级权限策略。

所有业务模块通过本模块校验当前账号对目标课程的操作权限，不在路由或前端自行推断
角色。操作名与 #9、#24、#63 讨论确认的权限标识一致。
"""

from enum import StrEnum
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from app import auth, models
from app.courses import CourseRole, PermissionDenied, UserNotFound, resolve_course_role


class CourseAction(StrEnum):
    """课程级操作标识。"""

    EDIT_COURSE = "course:edit"
    MANAGE_MEMBERS = "course:manage_members"
    VIDEO_UPLOAD = "video:upload"
    VIDEO_VIEW_UPLOADED = "video:view_uploaded"
    CONTENT_REVIEW = "content:review"
    CONTENT_PUBLISH = "content:publish"
    VIDEO_PREVIEW = "video:preview"
    VIDEO_PROCESS = "video:process"
    VIDEO_PLAY_PUBLISHED = "video:play_published"
    FEEDBACK_SUBMIT = "feedback:submit"


# 审核预览与学生播放分别授权，每次请求按目标课程的当前角色校验。
ACTION_ROLES: dict[CourseAction, frozenset[CourseRole]] = {
    CourseAction.EDIT_COURSE: frozenset({CourseRole.TEACHER}),
    CourseAction.MANAGE_MEMBERS: frozenset({CourseRole.TEACHER}),
    CourseAction.VIDEO_UPLOAD: frozenset({CourseRole.TEACHER}),
    CourseAction.VIDEO_VIEW_UPLOADED: frozenset({CourseRole.TEACHER, CourseRole.TA}),
    CourseAction.CONTENT_REVIEW: frozenset({CourseRole.TEACHER, CourseRole.TA}),
    CourseAction.CONTENT_PUBLISH: frozenset({CourseRole.TEACHER}),
    CourseAction.VIDEO_PREVIEW: frozenset({CourseRole.TEACHER, CourseRole.TA}),
    CourseAction.VIDEO_PROCESS: frozenset({CourseRole.TEACHER}),
    CourseAction.VIDEO_PLAY_PUBLISHED: frozenset({CourseRole.STUDENT}),
    CourseAction.FEEDBACK_SUBMIT: frozenset({CourseRole.STUDENT}),
}


def _as_action(action: CourseAction | str) -> CourseAction:
    try:
        return CourseAction(action)
    except ValueError:
        raise ValueError(f"未知的课程操作：{action}") from None


def require_course_permission(
    engine: Engine,
    identity: auth.UserIdentity,
    course_id: UUID,
    action: CourseAction | str,
    *,
    connection: sa.Connection | None = None,
) -> CourseRole:
    """校验当前身份对目标课程的操作权限，返回解析出的课程角色。

    课程不存在、账号不是成员、角色不满足该操作时都抛 PermissionDenied，调用方统一
    返回 403，不通过响应区分课程是否存在。
    """
    resolved_action = _as_action(action)
    role = resolve_course_role(engine, identity.id, course_id, connection=connection)
    if role is None or role not in ACTION_ROLES[resolved_action]:
        raise PermissionDenied(f"当前账号没有该课程的 {resolved_action.value} 权限。")
    return role


def require_session_course_permission(
    engine: Engine,
    token: str,
    course_id: UUID,
    action: CourseAction | str,
    *,
    connection: sa.Connection | None = None,
) -> tuple[auth.UserIdentity, CourseRole] | None:
    """在单次查询中完成会话校验与目标课程权限校验。

    会话无效或账号已停用时返回 None（调用方返回 401）；会话有效但无目标课程权限时
    抛 PermissionDenied（调用方返回 403），严格保持认证与授权错误边界。
    """
    resolved_action = _as_action(action)
    session = auth.read_session_with_course_role(engine, token, course_id, connection=connection)
    if session is None:
        return None
    identity, raw_role = session
    role = CourseRole(raw_role) if raw_role is not None else None
    if role is None or role not in ACTION_ROLES[resolved_action]:
        raise PermissionDenied(f"当前账号没有该课程的 {resolved_action.value} 权限。")
    return identity, role


def require_course_creation_permission(engine: Engine, identity: auth.UserIdentity) -> None:
    """校验账号是否已获创建课程的授权。"""
    with engine.connect() as connection:
        allowed = connection.execute(
            sa.select(models.users.c.can_create_course).where(
                models.users.c.id == identity.id, models.users.c.is_active,
            )
        ).scalar_one_or_none()
    if not allowed:
        raise PermissionDenied("当前账号没有创建课程的权限。")


def _grant_creation(connection: sa.Connection, user_id: UUID) -> None:
    updated = connection.execute(
        models.users.update().where(models.users.c.id == user_id).values(can_create_course=True)
    ).rowcount
    if not updated:
        raise UserNotFound("目标账号不存在。")


def _revoke_creation(connection: sa.Connection, user_id: UUID) -> None:
    updated = connection.execute(
        models.users.update().where(models.users.c.id == user_id).values(can_create_course=False)
    ).rowcount
    if not updated:
        raise UserNotFound("目标账号不存在。")


def grant_course_creation_permission(engine: Engine, user_id: UUID) -> None:
    """授予创建课程的权限。

    只由组内确认后的初始化脚本或管理操作调用，接口层不得接受客户端提交的授权字段。
    """
    with engine.begin() as connection:
        _grant_creation(connection, user_id)


def revoke_course_creation_permission(engine: Engine, user_id: UUID) -> None:
    """撤销创建课程的权限。已创建的课程和成员关系保持不变。"""
    with engine.begin() as connection:
        _revoke_creation(connection, user_id)
