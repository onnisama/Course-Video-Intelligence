import pytest

from app import database


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    for key in (
        "POSTGRES_DB",
        "POSTGRES_USER",
        "POSTGRES_HOST",
        "POSTGRES_PORT",
        "POSTGRES_PASSWORD",
        "POSTGRES_POOL_SIZE",
        "POSTGRES_MAX_OVERFLOW",
    ):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / ".env"
    monkeypatch.setattr(database, "_ENV_FILE", path)
    return path


def test_reads_dotenv_and_preserves_special_characters(env_file):
    example_value = "fixture:@ #${LITERAL}"
    env_file.write_text(f"POSTGRES_PASSWORD='{example_value}'\n", encoding="utf-8")

    url = database.create_database_engine().url

    assert url.drivername == "postgresql+psycopg"
    assert url.username == "course_video"
    assert url.host == "127.0.0.1"
    assert url.port == 5432
    assert url.database == "course_video"
    assert url.password == example_value


def test_process_environment_overrides_dotenv(env_file, monkeypatch):
    env_file.write_text("POSTGRES_PASSWORD=fixture\nPOSTGRES_PORT=5432\n", encoding="utf-8")
    monkeypatch.setenv("POSTGRES_PORT", "15432")
    monkeypatch.setenv("POSTGRES_DB", "course_video_test")

    url = database.create_database_engine().url

    assert url.port == 15432
    assert url.database == "course_video_test"


def test_requires_password(env_file):
    with pytest.raises(ValueError, match="POSTGRES_PASSWORD"):
        database.create_database_engine()


@pytest.mark.parametrize("port", ["invalid", "0", "65536"])
def test_rejects_invalid_port(env_file, monkeypatch, port):
    monkeypatch.setenv("POSTGRES_PASSWORD", "fixture")
    monkeypatch.setenv("POSTGRES_PORT", port)

    with pytest.raises(ValueError, match="POSTGRES_PORT"):
        database.create_database_engine()


def test_default_pool_configuration(env_file, monkeypatch):
    monkeypatch.setenv("POSTGRES_PASSWORD", "fixture")

    engine = database.create_database_engine()

    assert engine.pool.size() == 20
    assert engine.pool._max_overflow == 10
    assert engine.pool._pre_ping is True


def test_custom_pool_configuration_and_empty_fallback(env_file, monkeypatch):
    env_file.write_text(
        "POSTGRES_PASSWORD=fixture\nPOSTGRES_POOL_SIZE=25\nPOSTGRES_MAX_OVERFLOW=0\n",
        encoding="utf-8",
    )

    custom_engine = database.create_database_engine()
    assert custom_engine.pool.size() == 25
    assert custom_engine.pool._max_overflow == 0

    monkeypatch.setenv("POSTGRES_POOL_SIZE", "")
    monkeypatch.setenv("POSTGRES_MAX_OVERFLOW", "")
    fallback_engine = database.create_database_engine()
    assert fallback_engine.pool.size() == database.DEFAULT_POOL_SIZE
    assert fallback_engine.pool._max_overflow == database.DEFAULT_MAX_OVERFLOW


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("POSTGRES_POOL_SIZE", "0"),
        ("POSTGRES_POOL_SIZE", "-5"),
        ("POSTGRES_POOL_SIZE", "abc"),
        ("POSTGRES_MAX_OVERFLOW", "-1"),
        ("POSTGRES_MAX_OVERFLOW", "abc"),
    ],
)
def test_rejects_invalid_pool_settings(env_file, monkeypatch, name, value):
    monkeypatch.setenv("POSTGRES_PASSWORD", "fixture")
    monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match=name):
        database.create_database_engine()


def test_use_connection_reuses_provided_connection():
    sentinel = object()

    class FailEngine:
        def connect(self):
            raise AssertionError("不应再次从 engine 借出连接")

    with database.use_connection(FailEngine(), sentinel) as conn:
        assert conn is sentinel
