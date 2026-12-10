"""在隔离的开发数据库创建课程角色测试数据。

一次创建 9 个合成账号（教师、助教、学生各 3 个）、一门课程及其成员关系，供本地和
联调环境按 #49 的验收场景核对角色与课程权限。测试密码不写入仓库：优先读取
SEED_TEST_PASSWORD，未设置时在交互终端中提示输入。仅用于隔离环境，不得对真实课程
数据运行。
"""

import argparse
from dataclasses import dataclass
import os
from getpass import getpass
import sys
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app import auth, courses, models, permissions
from app.courses import CourseRole
from app.database import create_database_engine

PASSWORD_ENV = "SEED_TEST_PASSWORD"

TEST_ACCOUNTS: dict[CourseRole, tuple[str, ...]] = {
    CourseRole.TEACHER: ("teacher1", "teacher2", "teacher3"),
    CourseRole.TA: ("assistant1", "assistant2", "assistant3"),
    CourseRole.STUDENT: ("student1", "student2", "student3"),
}

ROLE_LABELS = {
    CourseRole.TEACHER: "教师",
    CourseRole.TA: "助教",
    CourseRole.STUDENT: "学生",
}


@dataclass(frozen=True)
class SeedResult:
    """初始化结果，供调用方核对课程和账号标识。"""

    course_id: UUID
    accounts: dict[CourseRole, tuple[auth.UserIdentity, ...]]


def resolve_password() -> str:
    """读取测试密码：优先使用环境变量，否则在交互终端中提示输入。"""
    password = os.environ.get(PASSWORD_ENV)
    if password is None:
        if not sys.stdin.isatty():
            raise SystemExit(f"请设置 {PASSWORD_ENV}，或在交互终端中运行并按提示输入测试密码。")
        password = getpass("9 个测试账号共用的测试密码：")
        if password != getpass("再次输入测试密码："):
            raise SystemExit("两次输入的测试密码不一致。")
    if not 1 <= len(password) <= auth.PASSWORD_MAX_LENGTH:
        raise SystemExit(f"测试密码长度应在 1 到 {auth.PASSWORD_MAX_LENGTH} 个字符之间。")
    return password


def seed(
    engine: Engine, *, course_title: str, password: str, accounts: dict[CourseRole, tuple[str, ...]] = TEST_ACCOUNTS,
) -> SeedResult:
    """创建测试账号、一门课程和三类角色的成员关系。

    教师账号同时获得创建课程的权限，其余教师以教师身份加入同一门课程。账号已存在、
    课程名称非法或数据库约束失败时抛出相应异常，由调用方处理。
    """
    usernames = [username for names in accounts.values() for username in names]
    if len(set(usernames)) != len(usernames):
        raise ValueError("测试账号名不能重复。")
    for username in usernames:
        if not 1 <= len(username) <= auth.USERNAME_MAX_LENGTH:
            raise ValueError(f"账号名长度应在 1 到 {auth.USERNAME_MAX_LENGTH} 个字符之间。")
    if not 1 <= len(password) <= auth.PASSWORD_MAX_LENGTH:
        raise ValueError(f"测试密码长度应在 1 到 {auth.PASSWORD_MAX_LENGTH} 个字符之间。")
    if not accounts.get(CourseRole.TEACHER):
        raise ValueError("至少需要一个教师账号。")

    with engine.connect() as connection:
        existing = connection.execute(
            sa.select(models.users.c.username).where(models.users.c.username.in_(usernames))
        ).scalars().all()
    if existing:
        raise ValueError(f"测试账号已存在：{'、'.join(sorted(existing))}。")

    created = {
        role: tuple(auth.create_account(engine, username, password) for username in names)
        for role, names in accounts.items()
    }

    for teacher in created[CourseRole.TEACHER]:
        permissions.grant_course_creation_permission(engine, teacher.id)

    owner = created[CourseRole.TEACHER][0]
    course_id = courses.create_course(engine, owner.id, course_title)
    for teacher in created[CourseRole.TEACHER][1:]:
        courses.add_course_teacher(engine, course_id, teacher.id, owner.id)
    for assistant in created[CourseRole.TA]:
        courses.grant_course_role(engine, course_id, assistant.id, CourseRole.TA, owner.id)
    for student in created[CourseRole.STUDENT]:
        courses.grant_course_role(engine, course_id, student.id, CourseRole.STUDENT, owner.id)

    return SeedResult(course_id=course_id, accounts=created)


def main() -> None:
    parser = argparse.ArgumentParser(description="在隔离的开发数据库创建课程角色测试数据")
    parser.add_argument("--course", default="合成课程", help="课程名称")
    arguments = parser.parse_args()

    password = resolve_password()
    try:
        engine = create_database_engine()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    try:
        result = seed(engine, course_title=arguments.course, password=password)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except IntegrityError:
        raise SystemExit("测试账号已存在，请更换账号名或清理隔离数据库。") from None
    except SQLAlchemyError:
        raise SystemExit("无法创建测试数据，请检查数据库连接和 Alembic 迁移。") from None
    finally:
        engine.dispose()

    print(f"课程已创建：{result.course_id}")
    for role, identities in result.accounts.items():
        print(f"{ROLE_LABELS[role]}：{'、'.join(identity.username for identity in identities)}")
    print(f"测试密码由组内私下约定，仓库和文档不记录明文；非交互执行时用 {PASSWORD_ENV} 传入。")


if __name__ == "__main__":
    main()
