"""用合成账号验证本地登录流程。"""

import argparse
from getpass import getpass
import sys

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.auth import PASSWORD_MAX_LENGTH, USERNAME_MAX_LENGTH, create_account
from app.database import create_database_engine


def main() -> None:
    parser = argparse.ArgumentParser(description="在隔离的开发数据库创建测试账号")
    parser.add_argument("username", help="合成测试账号名")
    username = parser.parse_args().username.strip()
    if not 1 <= len(username) <= USERNAME_MAX_LENGTH:
        raise SystemExit(f"测试账号名长度应在 1 到 {USERNAME_MAX_LENGTH} 个字符之间。")
    if not sys.stdin.isatty():
        raise SystemExit("请在交互终端中创建测试账号。")

    password = getpass("测试密码：")
    if not 1 <= len(password) <= PASSWORD_MAX_LENGTH or password != getpass("再次输入测试密码："):
        raise SystemExit("两次密码应一致且符合长度限制。")

    try:
        engine = create_database_engine()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    try:
        create_account(engine, username, password)
    except IntegrityError:
        raise SystemExit("测试账号已存在。") from None
    except SQLAlchemyError:
        raise SystemExit("无法创建测试账号，请检查数据库连接和 Alembic 迁移。") from None
    finally:
        engine.dispose()
    print("测试账号已创建。")


if __name__ == "__main__":
    main()
