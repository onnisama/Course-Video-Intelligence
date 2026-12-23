"""创建课程权限管理命令的测试。"""

import sys
from unittest.mock import Mock

import pytest

from app import grant_course_creation
from tests.support import add_user


def test_grant_cli_grants_lists_and_revokes(file_engine, monkeypatch, capsys):
    add_user(file_engine, "cli-teacher")
    monkeypatch.setattr(grant_course_creation, "create_database_engine", lambda: file_engine)

    monkeypatch.setattr(sys, "argv", ["grant_course_creation", "cli-teacher"])
    grant_course_creation.main()
    assert "已授予" in capsys.readouterr().out
    assert grant_course_creation.list_granted_accounts(file_engine) == [("cli-teacher", True)]

    monkeypatch.setattr(sys, "argv", ["grant_course_creation", "--list"])
    grant_course_creation.main()
    assert capsys.readouterr().out.strip() == "cli-teacher"

    monkeypatch.setattr(sys, "argv", ["grant_course_creation", "--revoke", "cli-teacher"])
    grant_course_creation.main()
    assert "已撤销" in capsys.readouterr().out
    assert grant_course_creation.list_granted_accounts(file_engine) == []


def test_grant_cli_marks_disabled_accounts(file_engine, monkeypatch, capsys):
    add_user(file_engine, "cli-disabled", active=False)
    monkeypatch.setattr(grant_course_creation, "create_database_engine", lambda: file_engine)

    monkeypatch.setattr(sys, "argv", ["grant_course_creation", "cli-disabled"])
    grant_course_creation.main()
    assert "已停用" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["grant_course_creation", "--list"])
    grant_course_creation.main()
    assert "cli-disabled（已停用）" in capsys.readouterr().out


def test_grant_cli_rejects_unknown_account_and_conflicting_flags(file_engine, monkeypatch):
    monkeypatch.setattr(grant_course_creation, "create_database_engine", lambda: file_engine)

    monkeypatch.setattr(sys, "argv", ["grant_course_creation", "missing-account"])
    with pytest.raises(SystemExit, match="账号不存在"):
        grant_course_creation.main()

    monkeypatch.setattr(sys, "argv", ["grant_course_creation", "--list", "cli-teacher"])
    with pytest.raises(SystemExit, match="--list"):
        grant_course_creation.main()


def test_grant_cli_and_find_account_reject_nul_without_querying_db(monkeypatch):
    engine = Mock()
    engine.connect.side_effect = AssertionError("不应在账号名含 NUL 时查询数据库")

    assert grant_course_creation.find_account(engine, "bad\x00user") is None

    monkeypatch.setattr(grant_course_creation, "create_database_engine", lambda: engine)
    monkeypatch.setattr(sys, "argv", ["grant_course_creation", "bad\x00user"])
    with pytest.raises(SystemExit, match="账号不存在"):
        grant_course_creation.main()
    engine.dispose.assert_called_once()
