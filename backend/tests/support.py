"""课程与权限测试的账号和课程构造辅助。"""

from uuid import uuid4

from app import auth, courses, models


def add_user(engine, username, *, active=True, can_create_course=False):
    identity = auth.UserIdentity(id=uuid4(), username=username)
    with engine.begin() as connection:
        connection.execute(
            models.users.insert().values(
                **identity.model_dump(),
                password_hash="fixture-hash",
                is_active=active,
                can_create_course=can_create_course,
            )
        )
    return identity


def add_course(engine, teacher):
    return courses.create_course(engine, teacher.id, f"合成课程 {uuid4().hex[:8]}")


def add_member(engine, course_id, role, granted_by):
    member = add_user(engine, f"member-{uuid4().hex[:8]}")
    courses.grant_course_role(engine, course_id, member.id, role, granted_by.id)
    return member
