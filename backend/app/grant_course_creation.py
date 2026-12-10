"""授予、撤销或查看账号创建课程的权限。

创建课程的权限由组内确认教师资格后授予，不提供 HTTP 接口，也不接受客户端提交的
授权字段。用法示例：

    python -m app.grant_course_creation teacher4
    python -m app.grant_course_creation --revoke teacher4
    python -m app.grant_course_creation --list
"""

import argparse

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from app import models, permissions
from app.database import create_database_engine


def find_account(engine: Engine, username: str) -> sa.Row | None:
    with engine.connect() as connection:
        return connection.execute(
            sa.select(models.users.c.id, models.users.c.is_active).where(models.users.c.username == username)
        ).one_or_none()


def list_granted_accounts(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        return list(
            connection.execute(
                sa.select(models.users.c.username)
                .where(models.users.c.can_create_course)
                .order_by(models.users.c.username)
            ).scalars()
        )


def _open_engine() -> Engine:
    try:
        return create_database_engine()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None


def main() -> None:
    parser = argparse.ArgumentParser(description="授予、撤销或查看账号创建课程的权限")
    parser.add_argument("username", nargs="?", help="目标账号名")
    parser.add_argument("--revoke", action="store_true", help="撤销创建课程的权限")
    parser.add_argument("--list", action="store_true", help="列出已获创建课程权限的账号")
    arguments = parser.parse_args()

    if arguments.list:
        if arguments.username or arguments.revoke:
            raise SystemExit("--list 不能与账号名或 --revoke 同时使用。")
        engine = _open_engine()
        try:
            names = list_granted_accounts(engine)
        finally:
            engine.dispose()
        if not names:
            print("当前没有已获创建课程权限的账号。")
        else:
            print("\n".join(names))
        return

    if not arguments.username:
        raise SystemExit("请提供目标账号名，或使用 --list 查看。")

    engine = _open_engine()
    try:
        account = find_account(engine, arguments.username.strip())
        if account is None:
            raise SystemExit("账号不存在。")
        if arguments.revoke:
            permissions.revoke_course_creation_permission(engine, account.id)
            print(f"已撤销 {arguments.username.strip()} 的创建课程权限。")
        else:
            permissions.grant_course_creation_permission(engine, account.id)
            print(f"已授予 {arguments.username.strip()} 创建课程的权限。")
        if not account.is_active:
            print("注意：该账号当前已停用，恢复启用后才能登录。")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
