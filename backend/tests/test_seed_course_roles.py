"""课程角色测试数据初始化的测试。"""

import io

import pytest
import sqlalchemy as sa

from app import auth, courses, models, permissions, seed_course_roles
from app.courses import CourseRole
from app.permissions import CourseAction


def test_seed_creates_nine_accounts_with_course_roles(engine):
    password = "fixture-seed-password"
    result = seed_course_roles.seed(engine, course_title="合成课程", password=password)

    assert [identity.username for identity in result.accounts[CourseRole.TEACHER]] == [
        "teacher1", "teacher2", "teacher3",
    ]
    assert [identity.username for identity in result.accounts[CourseRole.TA]] == [
        "assistant1", "assistant2", "assistant3",
    ]
    assert [identity.username for identity in result.accounts[CourseRole.STUDENT]] == [
        "student1", "student2", "student3",
    ]

    second_teacher = result.accounts[CourseRole.TEACHER][1]
    assert permissions.require_course_permission(
        engine, second_teacher, result.course_id, CourseAction.MANAGE_MEMBERS,
    ) is CourseRole.TEACHER
    permissions.require_course_creation_permission(engine, second_teacher)

    assistant = result.accounts[CourseRole.TA][0]
    assert permissions.require_course_permission(
        engine, assistant, result.course_id, CourseAction.VIDEO_VIEW_UPLOADED,
    ) is CourseRole.TA
    with pytest.raises(courses.PermissionDenied):
        permissions.require_course_permission(engine, assistant, result.course_id, CourseAction.MANAGE_MEMBERS)

    session = auth.start_session(engine, "student3", password)
    assert session is not None
    identity, _ = session
    assert permissions.require_course_permission(
        engine, identity, result.course_id, CourseAction.VIDEO_PLAY_PUBLISHED,
    ) is CourseRole.STUDENT


def test_seed_rejects_existing_accounts(engine):
    seed_course_roles.seed(engine, course_title="合成课程", password="fixture-password")

    with pytest.raises(ValueError, match="已存在"):
        seed_course_roles.seed(engine, course_title="另一门课程", password="fixture-password")


def test_seed_rejects_invalid_course_title_without_residue(engine):
    with pytest.raises(ValueError, match="课程名称"):
        seed_course_roles.seed(engine, course_title="   ", password="fixture-password")

    with engine.connect() as connection:
        assert connection.execute(sa.select(sa.func.count()).select_from(models.users)).scalar_one() == 0
        assert connection.execute(sa.select(sa.func.count()).select_from(models.courses)).scalar_one() == 0


def test_seed_rejects_invalid_configuration(engine):
    with pytest.raises(ValueError, match="不能重复"):
        seed_course_roles.seed(
            engine, course_title="合成课程", password="fixture-password",
            accounts={CourseRole.TEACHER: ("same",), CourseRole.TA: ("same",), CourseRole.STUDENT: ("s",)},
        )
    with pytest.raises(ValueError, match="账号名长度"):
        seed_course_roles.seed(
            engine, course_title="合成课程", password="fixture-password",
            accounts={CourseRole.TEACHER: ("",), CourseRole.TA: (), CourseRole.STUDENT: ()},
        )
    with pytest.raises(ValueError, match="账号名"):
        seed_course_roles.seed(
            engine, course_title="合成课程", password="fixture-password",
            accounts={CourseRole.TEACHER: ("bad\x00user",), CourseRole.TA: (), CourseRole.STUDENT: ()},
        )
    with pytest.raises(ValueError, match="课程名称"):
        seed_course_roles.seed(
            engine, course_title="A\x00B", password="fixture-password",
        )
    with pytest.raises(ValueError, match="至少需要一个教师账号"):
        seed_course_roles.seed(
            engine, course_title="合成课程", password="fixture-password",
            accounts={CourseRole.TEACHER: (), CourseRole.TA: ("ta",), CourseRole.STUDENT: ("student",)},
        )


def test_seed_password_comes_from_settings_or_prompt(monkeypatch):
    monkeypatch.setattr(seed_course_roles, "load_settings", lambda: {seed_course_roles.PASSWORD_ENV: "fixture-password"})
    assert seed_course_roles.resolve_password() == "fixture-password"

    monkeypatch.setattr(seed_course_roles, "load_settings", lambda: {seed_course_roles.PASSWORD_ENV: ""})
    with pytest.raises(SystemExit, match="长度"):
        seed_course_roles.resolve_password()

    # 未配置且没有交互终端时给出可操作的提示，不静默失败。
    monkeypatch.setattr(seed_course_roles, "load_settings", lambda: {})
    monkeypatch.setattr(seed_course_roles.sys, "stdin", io.StringIO(""))
    with pytest.raises(SystemExit, match=seed_course_roles.PASSWORD_ENV):
        seed_course_roles.resolve_password()
