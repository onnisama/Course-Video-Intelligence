"""课程成员查询与成员管理服务。

权限判定由调用方先通过 app.permissions 完成。本模块只处理成员数据的读取、账号
精确查找以及复用 app.courses 的授予和撤销事务。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from app import auth, courses, models
from app.courses import CourseRole


@dataclass(frozen=True)
class CourseMemberRecord:
    """课程成员列表和单条成员响应的数据来源。"""

    user_id: UUID
    username: str
    role: CourseRole
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class CourseMemberMutation:
    """一次授予或角色调整的结果，created 区分新建与更新。"""

    member: CourseMemberRecord
    created: bool


def _role_order() -> sa.Case[int]:
    return sa.case(
        (models.course_members.c.role == CourseRole.TEACHER.value, 0),
        (models.course_members.c.role == CourseRole.TA.value, 1),
        else_=2,
    )


def _member_select() -> sa.Select[tuple[UUID, str, str, datetime, datetime]]:
    return (
        sa.select(
            models.course_members.c.user_id,
            models.users.c.username,
            models.course_members.c.role,
            models.course_members.c.created_at,
            models.course_members.c.updated_at,
        )
        .join(models.users, models.users.c.id == models.course_members.c.user_id)
    )


def _to_record(row: sa.Row[tuple[UUID, str, str, datetime, datetime]]) -> CourseMemberRecord:
    return CourseMemberRecord(
        user_id=row.user_id,
        username=row.username,
        role=CourseRole(row.role),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def list_course_members(engine: Engine, course_id: UUID) -> list[CourseMemberRecord]:
    """按角色、授权时间和账号名稳定列出课程成员。"""
    query = (
        _member_select()
        .where(models.course_members.c.course_id == course_id)
        .order_by(
            _role_order(),
            models.course_members.c.created_at,
            models.users.c.username,
            models.course_members.c.user_id,
        )
    )
    with engine.connect() as connection:
        rows = connection.execute(query).all()
    return [_to_record(row) for row in rows]


def list_active_course_staff_ids(engine: Engine, course_id: UUID) -> list[UUID]:
    members = models.course_members
    users = models.users
    query = (
        sa.select(members.c.user_id)
        .join(users, users.c.id == members.c.user_id)
        .where(members.c.course_id == course_id, members.c.role.in_((CourseRole.TEACHER, CourseRole.TA)), users.c.is_active)
        .order_by(_role_order(), members.c.user_id)
    )
    with engine.connect() as connection:
        return list(connection.scalars(query))


def lookup_active_user_by_username(engine: Engine, username: str) -> auth.UserIdentity:
    """精确查找活跃账号，仅返回最小身份信息。"""
    normalized = auth.normalize_username(username)

    query = sa.select(models.users.c.id, models.users.c.username).where(
        models.users.c.username == normalized,
        models.users.c.is_active,
    )
    with engine.connect() as connection:
        row = connection.execute(query).one_or_none()
    if row is None:
        raise courses.UserNotFound("目标账号不存在或已停用。")
    return auth.UserIdentity(id=row.id, username=row.username)


def grant_course_member(
    engine: Engine, course_id: UUID, user_id: UUID, role: CourseRole, granted_by: UUID,
) -> CourseMemberMutation:
    """在单个事务内授予角色并读取账号名，返回完整成员记录。"""
    with engine.begin() as connection:
        membership = courses._grant_course_role(
            connection, course_id, user_id, role, granted_by,
        )
        username = connection.execute(
            sa.select(models.users.c.username).where(models.users.c.id == membership.user_id)
        ).scalar_one()
        return CourseMemberMutation(
            member=CourseMemberRecord(
                user_id=membership.user_id,
                username=username,
                role=membership.role,
                created_at=membership.created_at,
                updated_at=membership.updated_at,
            ),
            created=membership.created,
        )


def revoke_course_member(engine: Engine, course_id: UUID, user_id: UUID) -> None:
    """撤销学生或助教角色。"""
    courses.revoke_course_role(engine, course_id, user_id)
