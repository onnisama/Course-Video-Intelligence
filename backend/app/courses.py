"""课程与课程成员关系。

课程成员关系按课程记录账号角色。权限判定策略见 app.permissions，本模块只负责
数据模型和成员关系的读写，调用方须先完成权限校验。
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from app import models
from app.database import use_connection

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


@dataclass(frozen=True)
class CourseMembership:
    """一次成员授予的结果。created 为 True 表示新建，False 表示更新了已有角色。"""

    user_id: UUID
    role: CourseRole
    granted_by: UUID
    created_at: datetime
    updated_at: datetime
    created: bool


@dataclass(frozen=True)
class CourseRecord:
    """课程的基本信息，对应创建和编辑接口的响应。"""

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class CourseListing:
    """课程列表项，附带当前账号在该课程中的角色。"""

    course: CourseRecord
    role: CourseRole


def _now() -> datetime:
    return datetime.now(UTC)


def normalize_course_title(title: str) -> str:
    """校验并规范化课程名称，供创建课程、改名和测试数据初始化共用。"""
    normalized = title.strip()
    if not 1 <= len(normalized) <= COURSE_TITLE_MAX_LENGTH:
        raise ValueError(f"课程名称长度应在 1 到 {COURSE_TITLE_MAX_LENGTH} 个字符之间。")
    if "\x00" in normalized:
        raise ValueError("课程名称包含非法字符。")
    return normalized


def _lock_course(connection: sa.Connection, course_id: UUID) -> bool:
    """锁定课程行，串行化同一课程的成员写操作。SQLite 会忽略 FOR UPDATE。"""
    return connection.execute(
        sa.select(models.courses.c.id).where(models.courses.c.id == course_id).with_for_update()
    ).scalar_one_or_none() is not None


def _require_course(connection: sa.Connection, course_id: UUID) -> None:
    if not _lock_course(connection, course_id):
        raise CourseNotFound("课程不存在。")


def _require_active_account(connection: sa.Connection, user_id: UUID) -> None:
    is_active = connection.execute(
        sa.select(models.users.c.is_active).where(models.users.c.id == user_id)
    ).scalar_one_or_none()
    if not is_active:
        raise UserNotFound("目标账号不存在或已停用。")


def _grantable_role(role: CourseRole | str) -> CourseRole:
    if not isinstance(role, CourseRole) or role not in GRANTABLE_ROLES:
        raise ValueError("成员管理只能授予学生或助教角色。")
    return role


def _create_course(connection: sa.Connection, teacher_id: UUID, title: str) -> CourseRecord:
    """在调用方的事务中创建课程并写入创建者的教师关系。"""
    normalized = normalize_course_title(title)
    can_create = connection.execute(
        sa.select(models.users.c.can_create_course).where(
            models.users.c.id == teacher_id, models.users.c.is_active,
        )
    ).scalar_one_or_none()
    if not can_create:
        raise PermissionDenied("当前账号没有创建课程的权限。")

    course_id = uuid4()
    now = _now()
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
    return CourseRecord(id=course_id, title=normalized, created_at=now, updated_at=now)


def create_course(engine: Engine, teacher_id: UUID, title: str) -> UUID:
    """创建课程并返回 ID，供只需要课程标识的调用方使用。"""
    return create_course_record(engine, teacher_id, title).id


def create_course_record(engine: Engine, teacher_id: UUID, title: str) -> CourseRecord:
    """为有创建权限的账号创建课程，并在同一事务写入创建者的教师成员关系。

    创建权限来自 users.can_create_course，由组内确认后授予；没有该权限时抛
    PermissionDenied。课程名称为空或超长时抛 ValueError。
    """
    with engine.begin() as connection:
        return _create_course(connection, teacher_id, title)


def _grant_course_role(
    connection: sa.Connection, course_id: UUID, user_id: UUID, role: CourseRole, granted_by: UUID,
) -> CourseMembership:
    """在调用方的事务中授予或调整学生、助教角色。"""
    resolved = _grantable_role(role)
    _require_course(connection, course_id)
    _require_active_account(connection, user_id)

    existing = connection.execute(
        sa.select(models.course_members.c.role, models.course_members.c.created_at).where(
            models.course_members.c.course_id == course_id,
            models.course_members.c.user_id == user_id,
        )
    ).one_or_none()
    now = _now()

    if existing is None:
        connection.execute(
            models.course_members.insert().values(
                id=uuid4(), course_id=course_id, user_id=user_id, role=resolved.value,
                granted_by=granted_by, created_at=now, updated_at=now,
            )
        )
        return CourseMembership(user_id, resolved, granted_by, now, now, created=True)

    if existing.role == CourseRole.TEACHER.value:
        raise TeacherRoleImmutable("课程教师角色不能通过成员管理修改。")

    updated = connection.execute(
        models.course_members.update()
        .where(
            models.course_members.c.course_id == course_id,
            models.course_members.c.user_id == user_id,
        )
        .values(role=resolved.value, granted_by=granted_by, updated_at=now)
    )
    if updated.rowcount != 1:
        raise MemberNotFound("目标账号不是该课程的成员。")
    return CourseMembership(user_id, resolved, granted_by, existing.created_at, now, created=False)


def grant_course_role(
    engine: Engine, course_id: UUID, user_id: UUID, role: CourseRole, granted_by: UUID,
) -> CourseMembership:
    """授予或调整学生、助教角色。

    同一账号在一门课程中只保留一条成员关系，重复授予会更新角色，返回结果用
    ``created`` 区分新建与更新。目标账号不存在或已停用时抛 UserNotFound；已有教师
    关系时抛 TeacherRoleImmutable。
    """
    with engine.begin() as connection:
        return _grant_course_role(connection, course_id, user_id, role, granted_by)


def _revoke_course_role(connection: sa.Connection, course_id: UUID, user_id: UUID) -> None:
    """在调用方的事务中撤销学生或助教角色。"""
    _require_course(connection, course_id)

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

    deleted = connection.execute(
        models.course_members.delete().where(
            models.course_members.c.course_id == course_id,
            models.course_members.c.user_id == user_id,
        )
    )
    if deleted.rowcount != 1:
        raise MemberNotFound("目标账号不是该课程的成员。")


def revoke_course_role(engine: Engine, course_id: UUID, user_id: UUID) -> None:
    """撤销学生或助教角色，立即生效且不影响该账号在其他课程中的权限。"""
    with engine.begin() as connection:
        _revoke_course_role(connection, course_id, user_id)


def _add_course_teacher(
    connection: sa.Connection, course_id: UUID, user_id: UUID, granted_by: UUID,
) -> CourseMembership:
    """在调用方的事务中为课程追加教师成员关系。"""
    _require_course(connection, course_id)
    _require_active_account(connection, user_id)

    current_role = connection.execute(
        sa.select(models.course_members.c.role).where(
            models.course_members.c.course_id == course_id,
            models.course_members.c.user_id == user_id,
        )
    ).scalar_one_or_none()
    if current_role is not None:
        raise ValueError("该账号已是该课程成员，不能重复加入教师。")

    now = _now()
    connection.execute(
        models.course_members.insert().values(
            id=uuid4(), course_id=course_id, user_id=user_id, role=CourseRole.TEACHER.value,
            granted_by=granted_by, created_at=now, updated_at=now,
        )
    )
    return CourseMembership(user_id, CourseRole.TEACHER, granted_by, now, now, created=True)


def add_course_teacher(engine: Engine, course_id: UUID, user_id: UUID, granted_by: UUID) -> CourseMembership:
    """为已有课程追加教师成员关系。

    仅用于课程初始化（如多教师共建课程）和测试数据准备。成员管理接口只授予和调整学生、
    助教，不通过该函数把已有成员改为教师。
    """
    with engine.begin() as connection:
        return _add_course_teacher(connection, course_id, user_id, granted_by)


_COURSE_COLUMNS = (
    models.courses.c.id,
    models.courses.c.title,
    models.courses.c.created_at,
    models.courses.c.updated_at,
)


def _to_record(row: sa.Row) -> CourseRecord:
    return CourseRecord(id=row.id, title=row.title, created_at=row.created_at, updated_at=row.updated_at)


def get_course(engine: Engine, course_id: UUID) -> CourseRecord:
    """读取课程基本信息，课程不存在时抛 CourseNotFound。"""
    with engine.connect() as connection:
        row = connection.execute(
            sa.select(*_COURSE_COLUMNS).where(models.courses.c.id == course_id)
        ).one_or_none()
    if row is None:
        raise CourseNotFound("课程不存在。")
    return _to_record(row)


def rename_course(engine: Engine, course_id: UUID, title: str) -> CourseRecord:
    """修改课程名称并返回更新后的记录。

    调用方须先校验调用者的课程编辑权限；名称为空或超长时抛 ValueError。
    """
    normalized = normalize_course_title(title)
    with engine.begin() as connection:
        updated = connection.execute(
            models.courses.update()
            .where(models.courses.c.id == course_id)
            .values(title=normalized, updated_at=_now())
        )
        if updated.rowcount != 1:
            raise CourseNotFound("课程不存在。")
        row = connection.execute(
            sa.select(*_COURSE_COLUMNS).where(models.courses.c.id == course_id)
        ).one()
    return _to_record(row)


def _member_courses_query(user_id: UUID) -> sa.Select:
    return (
        sa.select(*_COURSE_COLUMNS, models.course_members.c.role)
        .join(models.course_members, models.course_members.c.course_id == models.courses.c.id)
        .join(models.users, models.users.c.id == models.course_members.c.user_id)
        .where(models.course_members.c.user_id == user_id, models.users.c.is_active)
    )


def get_course_for_user(engine: Engine, user_id: UUID, course_id: UUID) -> CourseListing:
    """在同一个查询中校验成员关系并读取课程，统一拒绝无权访问及不存在的课程。"""
    query = _member_courses_query(user_id).where(models.courses.c.id == course_id)
    with engine.connect() as connection:
        row = connection.execute(query).one_or_none()
    if row is None:
        raise PermissionDenied("当前账号没有该课程的访问权限。")
    return CourseListing(course=_to_record(row), role=CourseRole(row.role))


def list_courses_for_user(engine: Engine, user_id: UUID) -> list[CourseListing]:
    """列出账号以任一课程角色加入的课程，按名称和 ID 稳定排序。"""
    query = _member_courses_query(user_id).order_by(models.courses.c.title, models.courses.c.id)
    with engine.connect() as connection:
        rows = connection.execute(query).all()
    return [CourseListing(course=_to_record(row), role=CourseRole(row.role)) for row in rows]


def resolve_course_role(
    engine: Engine, user_id: UUID, course_id: UUID, *, connection: sa.Connection | None = None,
) -> CourseRole | None:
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
    with use_connection(engine, connection) as conn:
        role = conn.execute(query).scalar_one_or_none()
    return CourseRole(role) if role is not None else None
