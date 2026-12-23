from datetime import UTC, datetime, timedelta
from http.cookiejar import CookieJar
from secrets import token_urlsafe
import sys

import pytest
from fastapi.testclient import TestClient
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from app import auth, auth_routes, database, seed_auth_account
from app.main import app, create_app

ORIGIN = "http://127.0.0.1:5173"
COOKIE = auth_routes.get_auth_cookie_name()


@pytest.fixture
def login_fixture(monkeypatch):
    engine = sa.create_engine(
        "sqlite+pysqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    with engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys = ON")
        auth.metadata.create_all(connection)
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    password = token_urlsafe(24)
    identity = auth.create_account(engine, "fixture-user", password)
    with TestClient(app, base_url=ORIGIN) as client:
        yield engine, client, identity, password
    engine.dispose()


def sign_in(client, username, password, origin=ORIGIN):
    return client.post(
        "/api/auth/login", headers={"Origin": origin}, json={"username": username, "password": password},
    )


def test_login_cookie_persists_identity_and_stores_only_token_digest(login_fixture):
    engine, client, identity, password = login_fixture
    anonymous = client.get("/api/auth/me")
    assert anonymous.status_code == 401
    assert anonymous.json() == {"detail": {"code": "AUTH_REQUIRED"}}
    response = sign_in(client, identity.username, password)
    assert response.status_code == 200
    assert response.json() == identity.model_dump(mode="json")
    assert response.headers["cache-control"] == "no-store"
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Path=/api" in cookie
    assert "Secure" not in cookie
    token = client.cookies.get(COOKIE)
    assert token is not None
    with engine.connect() as connection:
        digest = connection.execute(sa.select(auth.login_sessions.c.token_digest)).scalar_one()
    assert digest == auth._token_digest(token)
    assert client.get("/api/auth/me").json() == response.json()


def test_https_session_cookie_is_secure(login_fixture):
    _, _, identity, password = login_fixture
    origin = "https://platform.test"
    with TestClient(app, base_url=origin) as client:
        response = sign_in(client, identity.username, password, origin)
        assert response.status_code == 200
        assert "Secure" in response.headers["set-cookie"]
        assert client.get("/api/auth/me").status_code == 200


def test_rejects_unknown_disabled_and_wrong_password_without_issuing_sessions(login_fixture):
    engine, client, identity, password = login_fixture
    disabled = auth.create_account(engine, "fixture-disabled", password)
    with engine.begin() as connection:
        connection.execute(auth.users.update().where(auth.users.c.id == disabled.id).values(is_active=False))
    for username, value in ("missing", password), (disabled.username, password), (identity.username, token_urlsafe(24)):
        response = sign_in(client, username, value)
        assert response.status_code == 401
        assert response.json() == {"detail": {"code": "INVALID_CREDENTIALS"}}
        assert "set-cookie" not in response.headers
    with engine.connect() as connection:
        assert connection.execute(sa.select(sa.func.count()).select_from(auth.login_sessions)).scalar_one() == 0


@pytest.mark.parametrize("unavailable", ["expired", "disabled"])
def test_an_existing_session_requires_a_current_active_account(login_fixture, unavailable):
    engine, client, identity, password = login_fixture
    assert sign_in(client, identity.username, password).status_code == 200
    with engine.begin() as connection:
        if unavailable == "expired":
            connection.execute(auth.login_sessions.update().values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        else:
            connection.execute(auth.users.update().where(auth.users.c.id == identity.id).values(is_active=False))
    assert client.get("/api/auth/me").status_code == 401


def test_logout_revokes_only_current_session_and_can_be_repeated(login_fixture):
    _, client, identity, password = login_fixture
    assert sign_in(client, identity.username, password).status_code == 200
    token = client.cookies.get(COOKIE)
    assert token is not None
    with TestClient(app, base_url=ORIGIN) as other_client:
        assert sign_in(other_client, identity.username, password).status_code == 200
        response = client.post("/api/auth/logout", headers={"Origin": ORIGIN})
        assert response.status_code == 204 and not response.content
        assert "Max-Age=0" in response.headers["set-cookie"]
        assert client.cookies.get(COOKIE) is None
        assert client.post("/api/auth/logout", headers={"Origin": ORIGIN}).status_code == 204
        client.cookies.set(COOKIE, token)
        assert client.get("/api/auth/me").status_code == 401
        assert other_client.get("/api/auth/me").status_code == 200


def test_auth_writes_require_same_origin_including_port(login_fixture):
    _, client, identity, password = login_fixture
    for origin in ("null", "http://127.0.0.1:5174", "https://another.test"):
        assert sign_in(client, identity.username, password, origin).status_code == 403
    assert client.post("/api/auth/logout").status_code == 403
    assert sign_in(client, identity.username, password).status_code == 200
    assert client.post("/api/auth/logout", headers={"Origin": "https://another.test"}).status_code == 403
    assert client.get("/api/auth/me").status_code == 200


def test_validation_responses_omit_submitted_password(login_fixture):
    _, client, _, password = login_fixture
    response = client.post("/api/auth/login", headers={"Origin": ORIGIN}, json={"password": password})
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "INVALID_REQUEST"}}


@pytest.mark.parametrize("username", ["teacher\x001", "\x00", " teacher\x001 "])
def test_login_rejects_nul_username_without_leaking_password(login_fixture, username):
    engine, client, _, password = login_fixture
    response = sign_in(client, username, password)
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "INVALID_REQUEST"}}
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    assert password not in response.text
    with engine.connect() as connection:
        assert connection.execute(sa.select(sa.func.count()).select_from(auth.login_sessions)).scalar_one() == 0


def test_login_handles_nul_in_password_as_invalid_credentials(login_fixture):
    _, client, identity, _ = login_fixture
    response = sign_in(client, identity.username, "wrong\x00password")
    assert response.status_code == 401
    assert response.json() == {"detail": {"code": "INVALID_CREDENTIALS"}}
    assert "set-cookie" not in response.headers


def test_auth_service_rejects_nul_username(login_fixture):
    engine, _, _, password = login_fixture
    assert auth.start_session(engine, "teacher\x001", password) is None
    with pytest.raises(ValueError, match="账号名"):
        auth.create_account(engine, "bad\x00user", password)


def test_seed_auth_account_cli_rejects_nul_username_before_prompt_or_db(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["seed_auth_account", "bad\x00user"])
    monkeypatch.setattr(seed_auth_account, "getpass", lambda *_args: (_ for _ in ()).throw(AssertionError("不应提示输入密码")))
    monkeypatch.setattr(
        seed_auth_account, "create_database_engine",
        lambda: (_ for _ in ()).throw(AssertionError("不应连接数据库")),
    )

    with pytest.raises(SystemExit, match="账号名"):
        seed_auth_account.main()


def test_account_names_are_unique(login_fixture):
    engine, _, identity, password = login_fixture
    with pytest.raises(IntegrityError):
        auth.create_account(engine, identity.username, password)


def test_cookie_name_uses_process_environment_then_dotenv(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    monkeypatch.setattr(database, "_ENV_FILE", env_file)
    monkeypatch.delenv("AUTH_COOKIE_NAME", raising=False)
    assert auth_routes.get_auth_cookie_name() == auth_routes.DEFAULT_COOKIE_NAME
    env_file.write_text("AUTH_COOKIE_NAME=fixture_from_file\n", encoding="utf-8")
    assert auth_routes.get_auth_cookie_name() == "fixture_from_file"
    monkeypatch.setenv("AUTH_COOKIE_NAME", "fixture_from_env")
    assert auth_routes.get_auth_cookie_name() == "fixture_from_env"
    monkeypatch.setenv("AUTH_COOKIE_NAME", "invalid; cookie")
    with pytest.raises(ValueError, match="AUTH_COOKIE_NAME"):
        create_app()


def test_app_rejects_reserved_cookie_name_at_startup(monkeypatch):
    monkeypatch.setenv("AUTH_COOKIE_NAME", "Path")
    with pytest.raises(ValueError, match="AUTH_COOKIE_NAME.*保留"):
        create_app()


def test_distinct_cookie_names_isolate_sessions_across_ports(login_fixture, monkeypatch):
    first_engine, _, first_identity, password = login_fixture
    second_engine = sa.create_engine(
        "sqlite+pysqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    try:
        auth.metadata.create_all(second_engine)
        second_identity = auth.create_account(second_engine, "fixture-second", password)
        monkeypatch.setenv("AUTH_COOKIE_NAME", "fixture_a_session")
        first_app = create_app()
        monkeypatch.setenv("AUTH_COOKIE_NAME", "fixture_b_session")
        second_app = create_app()
        second_origin = "http://127.0.0.1:5174"
        jar = CookieJar()
        with TestClient(first_app, base_url=ORIGIN, cookies=jar) as first, TestClient(
            second_app, base_url=second_origin, cookies=jar,
        ) as second:
            assert sign_in(first, first_identity.username, password).status_code == 200
            monkeypatch.setattr(auth_routes, "_auth_engine", lambda: second_engine)
            assert sign_in(second, second_identity.username, password, second_origin).status_code == 200
            assert {cookie.name for cookie in jar} == {"fixture_a_session", "fixture_b_session"}
            assert second.get("/api/auth/me").json() == second_identity.model_dump(mode="json")

            monkeypatch.setattr(auth_routes, "_auth_engine", lambda: first_engine)
            assert first.get("/api/auth/me").json() == first_identity.model_dump(mode="json")
            monkeypatch.setattr(auth_routes, "_auth_engine", lambda: second_engine)
            assert second.post("/api/auth/logout", headers={"Origin": second_origin}).status_code == 204
            assert second.get("/api/auth/me").status_code == 401

            monkeypatch.setattr(auth_routes, "_auth_engine", lambda: first_engine)
            assert first.get("/api/auth/me").json() == first_identity.model_dump(mode="json")
        assert any(
            parameter["in"] == "cookie" and parameter["name"] == "fixture_b_session"
            for parameter in second_app.openapi()["paths"]["/api/auth/me"]["get"]["parameters"]
        )
    finally:
        second_engine.dispose()
