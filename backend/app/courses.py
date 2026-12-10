"""课程与课程成员关系。

课程成员关系按课程记录账号角色。权限判定策略见 app.permissions，本模块只负责
数据模型和成员关系的读写，调用方须先完成权限校验。
"""

from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from app import models

COURSE_TITLE_MAX_LENGTH = models.COURSE_TITLE_MAX_LENGTH


class CourseRole(StrEnum):
    """课程内角色，取值与 course_members.role 的检查约束一致。"""

    TEACHER = "teacher"
    TA = "ta"
    STUDENT = "student"


# 成员管理只授予和调整学生、助教。教师关系在创建课程时写入，之后不可通过成员操作修改。
GRANTABLE_ROLES = frozenset({CourseRole.TA, CourseRole.STUDENT})


class CourseError(Exception):
    """课程领域错误。HTTP 层按 status_code 和 code 映射响应，不直接返回异常文本。"""

    status_code = 400
    code = "COURSE_ERROR"


class PermissionDenied(CourseError):
    """账号对目标课程没有所需操作权限。课程不存在时同样使用该错误，避免泄露存在性。"""

    status_code = 403
    code = "FORBIDDEN"


class CourseNotFound(CourseError):
    status_code = 404
    code = "COURSE_NOT_FOUND"


class UserNotFound(CourseError):
    status_code = 404
    code = "USER_NOT_FOUND"


class MemberNotFound(CourseError):
    status_code = 404
    code = "MEMBER_NOT_FOUND"


class TeacherRoleImmutable(CourseError):
    status_code = 409
    code = "CANNOT_MODIFY_TEACHER_ROLE"


def _now() -> datetime:
    return datetime.now(UTC)


def _course_exists(connection: sa.Connection, course_id: UUID) -> bool:
    return connection.execute(
        sa.select(models.courses.c.id).where(models.courses.c.id == course_id)
    ).scalar_one_or_none() is not None


def _normalize_title(title: str) -> str:
    normalized = title.strip()
    if not 1 <= len(normalized) <= COURSE_TITLE_MAX_LENGTH:
        raise ValueError(f"课程名称长度应在 1 到 {COURSE_TITLE_MAX_LENGTH} 个字符之间。")
    return normalized


def create_course(engine: Engine, teacher_id: UUID, title: str) -> UUID:
    """为有创建权限的账号创建课程，并在同一事务写入创建者的教师成员关系。

    创建权限来自 users.can_create_course，由组内确认后授予；没有该权限时抛
    PermissionDenied。课程名称为空或超长时抛 ValueError。
    """
    normalized = _normalize_title(title)
    course_id = uuid4()
    now = _now()
    with engine.begin() as connection:
        can_create = connection.execute(
            sa.select(models.users.c.can_create_course).where(
                models.users.c.id == teacher_id, models.users.c.is_active,
            )
        ).scalar_one_or_none()
        if not can_create:
            raise PermissionDenied("当前账号没有创建课程的权限。")

        connection.execute(
            models.courses.insert().values(
                id=course_id, title=normalized, created_by=teacher_id, created_at=now, updated_at=now,
            )
        )
        connection.execute(
            models.course_members.insert().values(
                id=uuid4(), course_id=course_id, user_id=teacher_id, role=CourseRole.TEACHER.value,
                granted_by=teacher_id, created_at=now, updated_at=now,
            )
        )
    return course_id


def add_course_teacher(engine: Engine, course_id: UUID, user_id: UUID, granted_by: UUID) -> None:
    """为已有课程追加教师成员关系。

    仅用于课程初始化（如多教师共建课程）和测试数据准备。成员管理接口只授予和调整学生、
    助教，不通过该函数把已有成员改为教师。
    """
    now = _now()
    with engine.begin() as connection:
        if not _course_exists(connection, course_id):
            raise CourseNotFound("课程不存在。")

        target_is_active = connection.execute(
            sa.select(models.users.c.is_active).where(models.users.c.id == user_id)
        ).scalar_one_or_none()
        if not target_is_active:
            raise UserNotFound("目标账号不存在或已停用。")

        current_role = connection.execute(
            sa.select(models.course_members.c.role).where(
                models.course_members.c.course_id == course_id,
                models.course_members.c.user_id == user_id,
            )
        ).scalar_one_or_none()
        if current_role is not None:
            raise ValueError("该账号已是该课程成员，不能重复加入教师。")

        connection.execute(
            models.course_members.insert().values(
                id=uuid4(), course_id=course_id, user_id=user_id, role=CourseRole.TEACHER.value,
                granted_by=granted_by, created_at=now, updated_at=now,
            )
        )


def grant_course_role(
    engine: Engine, course_id: UUID, user_id: UUID, role: CourseRole, granted_by: UUID,
) -> None:
    """授予或调整学生、助教角色。

    同一账号在一门课程中只保留一条成员关系，重复授予会更新角色。目标账号不存在或
    已停用时抛 UserNotFound；已有教师关系时抛 TeacherRoleImmutable。
    """
    if not isinstance(role, CourseRole) or role not in GRANTABLE_ROLES:
        raise ValueError("成员管理只能授予学生或助教角色。")

    now = _now()
    with engine.begin() as connection:
        if not _course_exists(connection, course_id):
            raise CourseNotFound("课程不存在。")

        target_is_active = connection.execute(
            sa.select(models.users.c.is_active).where(models.users.c.id == user_id)
        ).scalar_one_or_none()
        if not target_is_active:
            raise UserNotFound("目标账号不存在或已停用。")

        current_role = connection.execute(
            sa.select(models.course_members.c.role).where(
                models.course_members.c.course_id == course_id,
                models.course_members.c.user_id == user_id,
            )
        ).scalar_one_or_none()

        if current_role == CourseRole.TEACHER.value:
            raise TeacherRoleImmutable("课程教师角色不能通过成员管理修改。")
        if current_role is None:
            connection.execute(
                models.course_members.insert().values(
                    id=uuid4(), course_id=course_id, user_id=user_id, role=role.value,
                    granted_by=granted_by, created_at=now, updated_at=now,
                )
            )
        else:
            connection.execute(
                models.course_members.update()
                .where(
                    models.course_members.c.course_id == course_id,
                    models.course_members.c.user_id == user_id,
                )
                .values(role=role.value, granted_by=granted_by, updated_at=now)
            )


def revoke_course_role(engine: Engine, course_id: UUID, user_id: UUID) -> None:
    """撤销学生或助教角色，立即生效且不影响该账号在其他课程中的权限。"""
    with engine.begin() as connection:
        if not _course_exists(connection, course_id):
            raise CourseNotFound("课程不存在。")

        current_role = connection.execute(
            sa.select(models.course_members.c.role).where(
                models.course_members.c.course_id == course_id,
                models.course_members.c.user_id == user_id,
            )
        ).scalar_one_or_none()

        if current_role is None:
            raise MemberNotFound("目标账号不是该课程的成员。")
        if current_role == CourseRole.TEACHER.value:
            raise TeacherRoleImmutable("课程教师角色不能撤销。")

        connection.execute(
            models.course_members.delete().where(
                models.course_members.c.course_id == course_id,
                models.course_members.c.user_id == user_id,
            )
        )


def resolve_course_role(engine: Engine, user_id: UUID, course_id: UUID) -> CourseRole | None:
    """返回账号在目标课程中的角色，非成员、课程不存在或账号已停用时返回 None。"""
    query = (
        sa.select(models.course_members.c.role)
        .join(models.users, models.users.c.id == models.course_members.c.user_id)
        .where(
            models.course_members.c.course_id == course_id,
            models.course_members.c.user_id == user_id,
            models.users.c.is_active,
        )
    )
    with engine.connect() as connection:
        role = connection.execute(query).scalar_one_or_none()
    return CourseRole(role) if role is not None else None
