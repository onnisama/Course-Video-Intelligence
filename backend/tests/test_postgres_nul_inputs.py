"""真实 PostgreSQL 环境下的 NUL 字节输入回归测试（关联 #79）。

测试仅在显式设置 TEST_POSTGRES_URL 时运行，且每个用例在独立临时 Schema 内建表并
在结束后级联清理，绝不读取仓库 .env 或修改共享数据库。
"""

import os
from secrets import token_urlsafe
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa

from app import auth, auth_routes, course_member_routes, course_members, course_routes, courses, models, permissions
from app.main import create_app

pytestmark = pytest.mark.postgres

ORIGIN = "http://127.0.0.1:5173"


@pytest.fixture
def postgres_engine():
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        if os.environ.get("REQUIRE_POSTGRES_TESTS") == "1":
            pytest.fail("已启用 REQUIRE_POSTGRES_TESTS，但未设置 TEST_POSTGRES_URL。")
        pytest.skip("未设置 TEST_POSTGRES_URL，跳过真实 PostgreSQL 回归测试。")

    schema = f"test_nul_{uuid4().hex}"
    admin_engine = sa.create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
    assert admin_engine.dialect.name == "postgresql", "TEST_POSTGRES_URL 必须指向 PostgreSQL 数据库。"

    with admin_engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')

    engine = sa.create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5, "options": f"-c search_path={schema}"},
    )
    try:
        with engine.begin() as connection:
            models.metadata.create_all(connection)
        yield engine
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        admin_engine.dispose()


@pytest.fixture
def pg_client(postgres_engine, monkeypatch):
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: postgres_engine)
    monkeypatch.setattr(course_routes, "_course_engine", lambda: postgres_engine)
    monkeypatch.setattr(course_member_routes, "get_engine", lambda: postgres_engine)
    with TestClient(create_app(), base_url=ORIGIN) as client:
        yield client, postgres_engine


def test_postgres_driver_rejects_raw_nul_text_parameters(postgres_engine):
    """确认当前测试数据库确实为拒绝 NUL 字节的真实 PostgreSQL 实例。"""
    with pytest.raises(sa.exc.DataError):
        with postgres_engine.connect() as connection:
            connection.execute(sa.select(models.users.c.id).where(models.users.c.username == "teacher\x001"))


def test_postgres_course_create_and_rename_reject_nul_without_503(pg_client):
    client, engine = pg_client
    password = token_urlsafe(24)
    teacher = auth.create_account(engine, "pg-teacher", password)
    permissions.grant_course_creation_permission(engine, teacher.id)

    login_response = client.post(
        "/api/auth/login", headers={"Origin": ORIGIN}, json={"username": teacher.username, "password": password},
    )
    assert login_response.status_code == 200

    created = client.post("/api/courses", headers={"Origin": ORIGIN}, json={"title": "正常课程"})
    assert created.status_code == 201
    course_id = created.json()["id"]

    for bad_title in ("A\x00B", "\x00", " \x00 "):
        create_bad = client.post("/api/courses", headers={"Origin": ORIGIN}, json={"title": bad_title})
        assert create_bad.status_code == 422
        assert create_bad.json() == {"detail": {"code": "INVALID_REQUEST"}}
        assert create_bad.headers["cache-control"] == "no-store"

        rename_bad = client.patch(f"/api/courses/{course_id}", headers={"Origin": ORIGIN}, json={"title": bad_title})
        assert rename_bad.status_code == 422
        assert rename_bad.json() == {"detail": {"code": "INVALID_REQUEST"}}
        assert rename_bad.headers["cache-control"] == "no-store"

    with engine.connect() as connection:
        rows = connection.execute(sa.select(models.courses.c.title)).scalars().all()
    assert rows == ["正常课程"]

    renamed = client.patch(f"/api/courses/{course_id}", headers={"Origin": ORIGIN}, json={"title": "修订后课程"})
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "修订后课程"


def test_postgres_login_rejects_nul_username_without_503(pg_client):
    client, engine = pg_client
    password = token_urlsafe(24)
    teacher = auth.create_account(engine, "teacher1", password)

    unknown = client.post(
        "/api/auth/login", headers={"Origin": ORIGIN}, json={"username": "missing-user", "password": password},
    )
    assert unknown.status_code == 401
    assert unknown.json() == {"detail": {"code": "INVALID_CREDENTIALS"}}

    for bad_username in ("teacher\x001", "\x00", " teacher\x001 "):
        rejected = client.post(
            "/api/auth/login", headers={"Origin": ORIGIN}, json={"username": bad_username, "password": password},
        )
        assert rejected.status_code == 422
        assert rejected.json() == {"detail": {"code": "INVALID_REQUEST"}}
        assert rejected.headers["cache-control"] == "no-store"
        assert "set-cookie" not in rejected.headers
        assert password not in rejected.text

    nul_password = client.post(
        "/api/auth/login", headers={"Origin": ORIGIN}, json={"username": teacher.username, "password": "bad\x00pw"},
    )
    assert nul_password.status_code == 401
    assert nul_password.json() == {"detail": {"code": "INVALID_CREDENTIALS"}}

    with engine.connect() as connection:
        assert connection.execute(sa.select(sa.func.count()).select_from(models.login_sessions)).scalar_one() == 0

    ok = client.post(
        "/api/auth/login", headers={"Origin": ORIGIN}, json={"username": teacher.username, "password": password},
    )
    assert ok.status_code == 200
    assert ok.json() == teacher.model_dump(mode="json")


def test_postgres_service_boundaries_reject_nul_inputs(postgres_engine):
    password = token_urlsafe(24)
    teacher = auth.create_account(postgres_engine, "pg-service-teacher", password)
    permissions.grant_course_creation_permission(postgres_engine, teacher.id)
    course_id = courses.create_course(postgres_engine, teacher.id, "服务层正常课程")

    with pytest.raises(ValueError, match="课程名称"):
        courses.create_course(postgres_engine, teacher.id, "A\x00B")
    with pytest.raises(ValueError, match="课程名称"):
        courses.rename_course(postgres_engine, course_id, "A\x00B")
    assert courses.get_course(postgres_engine, course_id).title == "服务层正常课程"

    assert auth.start_session(postgres_engine, "teacher\x001", password) is None
    with pytest.raises(ValueError, match="账号名"):
        auth.create_account(postgres_engine, "bad\x00user", password)
    with pytest.raises(ValueError, match="账号名"):
        course_members.lookup_active_user_by_username(postgres_engine, "bad\x00user")
