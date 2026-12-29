"""课程角色、成员关系与权限校验的测试。"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from app import courses, models, permissions
from app.courses import CourseRole
from app.permissions import CourseAction
from tests.support import add_course, add_member, add_user

ACTION_MATRIX = [
    (CourseRole.TEACHER, CourseAction.EDIT_COURSE, True),
    (CourseRole.TEACHER, CourseAction.MANAGE_MEMBERS, True),
    (CourseRole.TEACHER, CourseAction.VIDEO_UPLOAD, True),
    (CourseRole.TEACHER, CourseAction.VIDEO_VIEW_UPLOADED, True),
    (CourseRole.TEACHER, CourseAction.VIDEO_PREVIEW, True),
    (CourseRole.TEACHER, CourseAction.CONTENT_REVIEW, True),
    (CourseRole.TEACHER, CourseAction.CONTENT_PUBLISH, True),
    (CourseRole.TEACHER, CourseAction.VIDEO_PLAY_PUBLISHED, False),
    (CourseRole.TEACHER, CourseAction.FEEDBACK_SUBMIT, False),
    (CourseRole.TA, CourseAction.EDIT_COURSE, False),
    (CourseRole.TA, CourseAction.MANAGE_MEMBERS, False),
    (CourseRole.TA, CourseAction.VIDEO_UPLOAD, False),
    (CourseRole.TA, CourseAction.VIDEO_VIEW_UPLOADED, True),
    (CourseRole.TA, CourseAction.VIDEO_PREVIEW, True),
    (CourseRole.TA, CourseAction.CONTENT_REVIEW, True),
    (CourseRole.TA, CourseAction.CONTENT_PUBLISH, False),
    (CourseRole.TA, CourseAction.VIDEO_PLAY_PUBLISHED, False),
    (CourseRole.TA, CourseAction.FEEDBACK_SUBMIT, False),
    (CourseRole.STUDENT, CourseAction.EDIT_COURSE, False),
    (CourseRole.STUDENT, CourseAction.MANAGE_MEMBERS, False),
    (CourseRole.STUDENT, CourseAction.VIDEO_UPLOAD, False),
    (CourseRole.STUDENT, CourseAction.VIDEO_VIEW_UPLOADED, False),
    (CourseRole.STUDENT, CourseAction.VIDEO_PREVIEW, False),
    (CourseRole.STUDENT, CourseAction.CONTENT_REVIEW, False),
    (CourseRole.STUDENT, CourseAction.CONTENT_PUBLISH, False),
    (CourseRole.STUDENT, CourseAction.VIDEO_PLAY_PUBLISHED, True),
    (CourseRole.STUDENT, CourseAction.FEEDBACK_SUBMIT, True),
]


@pytest.mark.parametrize("role, action, allowed", ACTION_MATRIX)
def test_action_role_matrix(engine, role, action, allowed):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    identity = teacher if role is CourseRole.TEACHER else add_member(engine, course_id, role, teacher)

    if allowed:
        assert permissions.require_course_permission(engine, identity, course_id, action) is role
    else:
        with pytest.raises(courses.PermissionDenied):
            permissions.require_course_permission(engine, identity, course_id, action)


@pytest.mark.parametrize("action", list(CourseAction))
def test_non_member_is_denied_for_every_action(engine, action):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    outsider = add_user(engine, "fixture-outsider")

    with pytest.raises(courses.PermissionDenied):
        permissions.require_course_permission(engine, outsider, course_id, action)


def test_missing_course_is_denied_like_missing_membership(engine):
    outsider = add_user(engine, "fixture-outsider")

    with pytest.raises(courses.PermissionDenied):
        permissions.require_course_permission(engine, outsider, uuid4(), CourseAction.MANAGE_MEMBERS)


def test_membership_is_scoped_to_each_course(engine):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    first_course = add_course(engine, teacher)
    second_course = add_course(engine, teacher)
    account = add_user(engine, "fixture-account")

    courses.grant_course_role(engine, first_course, account.id, CourseRole.TA, teacher.id)
    courses.grant_course_role(engine, second_course, account.id, CourseRole.STUDENT, teacher.id)

    assert permissions.require_course_permission(
        engine, account, first_course, CourseAction.VIDEO_VIEW_UPLOADED,
    ) is CourseRole.TA
    assert permissions.require_course_permission(
        engine, account, second_course, CourseAction.VIDEO_PLAY_PUBLISHED,
    ) is CourseRole.STUDENT
    # 课程 A 的助教权限不授予访问课程 B 管理侧列表的能力。
    with pytest.raises(courses.PermissionDenied):
        permissions.require_course_permission(engine, account, second_course, CourseAction.VIDEO_VIEW_UPLOADED)
    with pytest.raises(courses.PermissionDenied):
        permissions.require_course_permission(engine, account, first_course, CourseAction.VIDEO_PLAY_PUBLISHED)


def test_disabled_account_loses_course_permission(engine):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    member = add_member(engine, course_id, CourseRole.STUDENT, teacher)

    with engine.begin() as connection:
        connection.execute(models.users.update().where(models.users.c.id == member.id).values(is_active=False))

    assert courses.resolve_course_role(engine, member.id, course_id) is None
    with pytest.raises(courses.PermissionDenied):
        permissions.require_course_permission(engine, member, course_id, CourseAction.VIDEO_PLAY_PUBLISHED)


def test_unknown_action_is_rejected(engine):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)

    with pytest.raises(ValueError, match="未知的课程操作"):
        permissions.require_course_permission(engine, teacher, course_id, "course:unknown")


@pytest.mark.parametrize("role", [CourseRole.TA, CourseRole.STUDENT])
def test_course_creation_requires_granted_permission(engine, role):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    account = add_member(engine, course_id, role, teacher)

    with pytest.raises(courses.PermissionDenied):
        permissions.require_course_creation_permission(engine, account)
    with pytest.raises(courses.PermissionDenied):
        courses.create_course(engine, account.id, "不应创建的课程")

    with engine.connect() as connection:
        assert connection.execute(sa.select(sa.func.count()).select_from(models.courses)).scalar_one() == 1


def test_granted_teacher_can_create_course_with_membership(engine):
    teacher = add_user(engine, "fixture-teacher")
    with pytest.raises(courses.PermissionDenied):
        courses.create_course(engine, teacher.id, "未授权课程")

    permissions.grant_course_creation_permission(engine, teacher.id)
    permissions.require_course_creation_permission(engine, teacher)
    course_id = courses.create_course(engine, teacher.id, "  第一门课程  ")

    with engine.connect() as connection:
        title = connection.execute(
            sa.select(models.courses.c.title).where(models.courses.c.id == course_id)
        ).scalar_one()
        roles = connection.execute(
            sa.select(models.course_members.c.role).where(models.course_members.c.course_id == course_id)
        ).scalars().all()
    assert title == "第一门课程"
    assert roles == [CourseRole.TEACHER.value]


@pytest.mark.parametrize("title", ["", "   ", "长" * 201, "A\x00B", "\x00"])
def test_create_course_rejects_invalid_title(engine, title):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)

    with pytest.raises(ValueError, match="课程名称"):
        courses.create_course(engine, teacher.id, title)
    with engine.connect() as connection:
        assert connection.execute(sa.select(sa.func.count()).select_from(models.courses)).scalar_one() == 0


@pytest.mark.parametrize("title", ["", "   ", "长" * 201, "A\x00B", "\x00"])
def test_rename_course_rejects_invalid_title(engine, title):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    original_title = courses.get_course(engine, course_id).title

    with pytest.raises(ValueError, match="课程名称"):
        courses.rename_course(engine, course_id, title)
    assert courses.get_course(engine, course_id).title == original_title


def test_grant_updates_existing_membership_instead_of_duplicating(engine):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    account = add_user(engine, "fixture-account")

    first = courses.grant_course_role(engine, course_id, account.id, CourseRole.STUDENT, teacher.id)
    second = courses.grant_course_role(engine, course_id, account.id, CourseRole.TA, teacher.id)

    assert first.created is True and first.role is CourseRole.STUDENT
    assert second.created is False and second.role is CourseRole.TA
    with engine.connect() as connection:
        rows = connection.execute(
            sa.select(models.course_members.c.role, models.course_members.c.granted_by).where(
                models.course_members.c.course_id == course_id,
                models.course_members.c.user_id == account.id,
            )
        ).all()
    assert [(row.role, row.granted_by) for row in rows] == [(CourseRole.TA.value, teacher.id)]


def test_grant_rejects_unknown_or_disabled_account(engine):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    disabled = add_user(engine, "fixture-disabled", active=False)

    with pytest.raises(courses.UserNotFound):
        courses.grant_course_role(engine, course_id, uuid4(), CourseRole.STUDENT, teacher.id)
    with pytest.raises(courses.UserNotFound):
        courses.grant_course_role(engine, course_id, disabled.id, CourseRole.STUDENT, teacher.id)


def test_grant_rejects_missing_course(engine):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    account = add_user(engine, "fixture-account")

    with pytest.raises(courses.CourseNotFound):
        courses.grant_course_role(engine, uuid4(), account.id, CourseRole.STUDENT, teacher.id)


@pytest.mark.parametrize("role", [CourseRole.TEACHER, "admin"])
def test_grant_rejects_roles_outside_member_management(engine, role):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    account = add_user(engine, "fixture-account")

    with pytest.raises(ValueError, match="学生或助教"):
        courses.grant_course_role(engine, course_id, account.id, role, teacher.id)


def test_existing_teacher_membership_cannot_be_changed_or_revoked(engine):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)

    with pytest.raises(courses.TeacherRoleImmutable):
        courses.grant_course_role(engine, course_id, teacher.id, CourseRole.STUDENT, teacher.id)
    with pytest.raises(courses.TeacherRoleImmutable):
        courses.revoke_course_role(engine, course_id, teacher.id)
    assert courses.resolve_course_role(engine, teacher.id, course_id) is CourseRole.TEACHER


def test_revoke_removes_only_the_target_membership(engine):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    first_course = add_course(engine, teacher)
    second_course = add_course(engine, teacher)
    account = add_user(engine, "fixture-account")
    courses.grant_course_role(engine, first_course, account.id, CourseRole.TA, teacher.id)
    courses.grant_course_role(engine, second_course, account.id, CourseRole.TA, teacher.id)

    courses.revoke_course_role(engine, first_course, account.id)

    assert courses.resolve_course_role(engine, account.id, first_course) is None
    assert courses.resolve_course_role(engine, account.id, second_course) is CourseRole.TA
    with pytest.raises(courses.PermissionDenied):
        permissions.require_course_permission(engine, account, first_course, CourseAction.VIDEO_VIEW_UPLOADED)
    assert permissions.require_course_permission(
        engine, account, second_course, CourseAction.VIDEO_VIEW_UPLOADED,
    ) is CourseRole.TA


def test_revoke_rejects_missing_member(engine):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    outsider = add_user(engine, "fixture-outsider")

    with pytest.raises(courses.MemberNotFound):
        courses.revoke_course_role(engine, course_id, outsider.id)


def test_add_course_teacher_appends_second_teacher(engine):
    owner = add_user(engine, "fixture-owner", can_create_course=True)
    course_id = add_course(engine, owner)
    colleague = add_user(engine, "fixture-colleague")

    courses.add_course_teacher(engine, course_id, colleague.id, owner.id)

    assert courses.resolve_course_role(engine, colleague.id, course_id) is CourseRole.TEACHER
    with pytest.raises(ValueError, match="已是该课程成员"):
        courses.add_course_teacher(engine, course_id, colleague.id, owner.id)


def test_revoking_creation_permission_keeps_existing_courses(engine):
    teacher = add_user(engine, "fixture-teacher")
    permissions.grant_course_creation_permission(engine, teacher.id)
    course_id = add_course(engine, teacher)

    permissions.revoke_course_creation_permission(engine, teacher.id)

    with pytest.raises(courses.PermissionDenied):
        permissions.require_course_creation_permission(engine, teacher)
    assert courses.resolve_course_role(engine, teacher.id, course_id) is CourseRole.TEACHER


def test_creation_permission_operations_reject_unknown_account(engine):
    with pytest.raises(courses.UserNotFound):
        permissions.grant_course_creation_permission(engine, uuid4())
    with pytest.raises(courses.UserNotFound):
        permissions.revoke_course_creation_permission(engine, uuid4())


def test_database_rejects_unknown_role(engine):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    # 使用尚未加入该课程的账号，避免同时触发唯一约束而掩盖检查约束。
    outsider = add_user(engine, "fixture-outsider")
    now = datetime.now(UTC)

    with pytest.raises(IntegrityError) as error:
        with engine.begin() as connection:
            connection.execute(
                models.course_members.insert().values(
                    id=uuid4(), course_id=course_id, user_id=outsider.id, role="admin",
                    granted_by=teacher.id, created_at=now, updated_at=now,
                )
            )
    assert "ck_course_members_role" in str(error.value.orig)


def test_membership_is_unique_per_course_and_user(engine):
    teacher = add_user(engine, "fixture-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    now = datetime.now(UTC)

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                models.course_members.insert().values(
                    id=uuid4(), course_id=course_id, user_id=teacher.id, role=CourseRole.STUDENT.value,
                    granted_by=teacher.id, created_at=now, updated_at=now,
                )
            )
