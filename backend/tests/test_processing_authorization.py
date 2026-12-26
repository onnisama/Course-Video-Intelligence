"""#26 外发授权接口和生成/发送前的校验回归，使用合成数据。"""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa

from app import auth, auth_routes, courses, models, permissions, processing_authorization as authorization
from app.main import create_app
from tests.support import add_course, add_video

_ORIGIN = "http://127.0.0.1:5173"
_HEADERS = {"Origin": _ORIGIN}
_PASSWORD = "fixture-only-course26"
_FULL_PURPOSE = authorization.ProcessingPurpose.SUBTITLE_AND_CHAPTER_GENERATION
_SUBTITLE_PURPOSE = authorization.ProcessingPurpose.SUBTITLE_GENERATION
_LEGACY_PURPOSE = "仅用于字幕校对，不授权生成章节和摘要"
_SCOPE = {
    "services": ["asr", "llm"],
    "data_categories": ["audio", "subtitle_text"],
    "recipients": {"asr": "bailian", "llm": "tongji"},
    "purpose": _FULL_PURPOSE,
}
_ASR_SCOPE = {
    "services": ["asr"],
    "data_categories": ["audio"],
    "recipients": {"asr": "bailian"},
    "purpose": _SUBTITLE_PURPOSE,
}
_TABLE = models.external_processing_authorizations


@pytest.fixture
def scenario(engine, monkeypatch):
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    teacher = auth.create_account(engine, "authorization-teacher", _PASSWORD)
    permissions.grant_course_creation_permission(engine, teacher.id)
    course_id = add_course(engine, teacher)
    video_id = add_video(engine, course_id, teacher.id)
    with TestClient(create_app(), base_url=_ORIGIN) as client:
        _login(client, teacher)
        yield client, teacher, course_id, video_id


def _login(client, actor):
    result = client.post("/api/auth/login", headers=_HEADERS, json={
        "username": actor.username, "password": _PASSWORD,
    })
    assert result.status_code == 200


def _url(course_id, video_id):
    return f"/api/courses/{course_id}/videos/{video_id}/processing-authorization"


def _confirm(client, url, scope=None):
    response = client.post(url, headers=_HEADERS, json=_SCOPE if scope is None else scope)
    assert response.status_code == 201, response.json()
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def _error(response, status, code):
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"code": code}}


def _rows(engine, table=_TABLE):
    with engine.connect() as connection:
        return connection.execute(sa.select(table)).mappings().all()


def _expire(engine):
    now = datetime.now(UTC)
    with engine.begin() as connection:
        connection.execute(_TABLE.update().values(
            confirmed_at=now - timedelta(hours=2), valid_until=now - timedelta(hours=1),
        ))


@pytest.mark.parametrize("expired", [False, True])
def test_confirm_renew_and_revoke_preserves_history(engine, scenario, expired):
    client, teacher, course_id, video_id = scenario
    url = _url(course_id, video_id)
    assert client.get(url).json() == {"authorization": None}
    deadline = datetime.now(UTC) + timedelta(hours=1)
    old = _confirm(client, url, {**_SCOPE, "valid_until": deadline.isoformat()})
    assert old["confirmed_by"] == str(teacher.id)
    assert old["purpose"] == _FULL_PURPOSE
    assert datetime.fromisoformat(old["valid_until"]) == deadline
    assert old["revoked_at"] is None
    assert client.get(url).json() == old
    if expired:
        _expire(engine)
        assert client.get(url).json() == {"authorization": None}

    current = _confirm(client, url, _ASR_SCOPE)
    assert current["authorization_id"] != old["authorization_id"]
    assert client.get(url).json() == current
    for _ in range(2):
        response = client.delete(url, headers=_HEADERS)
        assert response.status_code == 204 and not response.content
        assert response.headers["cache-control"] == "no-store"
    assert client.get(url).json() == {"authorization": None}
    records = _rows(engine)
    assert len(records) == 2
    assert all(row["revoked_by"] == teacher.id and row["revoked_at"] for row in records)
    assert {row["video_id"] for row in records} == {video_id}


@pytest.mark.parametrize("role", [None, "student", "ta", "outside_teacher"])
def test_only_teacher_of_target_course_can_read_or_mutate(engine, scenario, role):
    teacher_client, teacher, course_id, video_id = scenario
    url = _url(course_id, video_id)
    current = _confirm(teacher_client, url)
    with TestClient(create_app(), base_url=_ORIGIN) as outsider:
        if role:
            actor = auth.create_account(engine, "authorization-outsider", _PASSWORD)
            if role == "outside_teacher":
                permissions.grant_course_creation_permission(engine, actor.id)
                add_course(engine, actor)
            else:
                courses.grant_course_role(engine, course_id, actor.id, courses.CourseRole(role), teacher.id)
            _login(outsider, actor)
        for method in ("GET", "POST", "DELETE"):
            body = {"json": _SCOPE} if method == "POST" else {}
            response = outsider.request(method, url, headers=_HEADERS, **body)
            if role:
                _error(response, 403, "FORBIDDEN")
            else:
                _error(response, 401, "AUTH_REQUIRED")
    assert teacher_client.get(url).json() == current
    assert len(_rows(engine)) == 1


def test_teacher_cannot_mutate_video_through_another_course_or_origin(engine, scenario):
    client, teacher, course_id, video_id = scenario
    url = _url(course_id, video_id)
    current = _confirm(client, url)
    other_course = add_course(engine, teacher)
    for hidden in (_url(other_course, video_id), _url(course_id, uuid4())):
        _error(client.get(hidden), 404, "VIDEO_NOT_FOUND")
        _error(client.post(hidden, headers=_HEADERS, json=_SCOPE), 404, "VIDEO_NOT_FOUND")
        _error(client.delete(hidden, headers=_HEADERS), 404, "VIDEO_NOT_FOUND")
    cross_origin = {"Origin": "https://different.example"}
    _error(client.post(url, headers=cross_origin, json=_SCOPE), 403, "ORIGIN_FORBIDDEN")
    _error(client.delete(url, headers=cross_origin), 403, "ORIGIN_FORBIDDEN")
    assert client.get(url).json() == current
    assert len(_rows(engine)) == 1


@pytest.mark.parametrize("invalid_field", [
    {"services": ["llm"]},
    {"services": ["asr", "asr"]},
    {"data_categories": ["audio", "audio"]},
    {"data_categories": []},
    {"data_categories": ["source_video"]},
    {"services": ["asr"], "data_categories": ["subtitle_text"]},
    {"services": ["asr", "llm"], "data_categories": ["audio"]},
    {"services": ["asr", "llm"], "data_categories": ["subtitle_text"]},
    {"recipients": None},
    {"recipients": {}},
    {"recipients": {"asr": "bailian"}},
    {"recipients": {"asr": "other", "llm": "tongji"}},
    {"recipients": {"asr": "bailian", "llm": "other"}},
    {"recipients": {"asr": "bailian", "llm": "tongji", "extra": "bailian"}},
    {"services": ["asr"], "data_categories": ["audio"], "recipients": {"asr": "bailian", "llm": "tongji"}},
    {"services": ["asr"], "data_categories": ["audio"], "recipients": {"asr": "other"}},
    {"services": ["asr"], "data_categories": ["audio"], "recipients": {"llm": "tongji"}},
    {"purpose": _LEGACY_PURPOSE},
    {"purpose": ""},
    {"purpose": "  "},
    {"purpose": None},
    {"purpose": f" {_FULL_PURPOSE} "},
    {"purpose": "a" * 201},
    {"valid_until": "2000-01-01T00:00:00Z"},
    {"valid_until": "2099-01-01T00:00:00"},
    {"confirmed_by": "client-supplied"},
])
def test_invalid_confirmation_leaves_previous_record_unchanged(engine, scenario, invalid_field):
    client, _, course_id, video_id = scenario
    url = _url(course_id, video_id)
    current = _confirm(client, url)
    _error(client.post(url, headers=_HEADERS, json={**_SCOPE, **invalid_field}), 422, "INVALID_REQUEST")
    assert client.get(url).json() == current
    assert len(_rows(engine)) == 1


def test_missing_recipients_field_leaves_previous_record_unchanged(engine, scenario):
    client, _, course_id, video_id = scenario
    url = _url(course_id, video_id)
    current = _confirm(client, url)
    payload = {key: value for key, value in _SCOPE.items() if key != "recipients"}
    _error(client.post(url, headers=_HEADERS, json=payload), 422, "INVALID_REQUEST")
    assert client.get(url).json() == current
    assert len(_rows(engine)) == 1


@pytest.mark.parametrize("elapsed_us", [-1, 0, 1])
def test_expiry_boundary_is_identical_in_query_admission_and_outbound_checks(engine, scenario, monkeypatch, elapsed_us):
    client, _, course_id, video_id = scenario
    url = _url(course_id, video_id)
    deadline = datetime(2099, 1, 1, tzinfo=UTC)
    saved = _confirm(client, url, {**_SCOPE, "valid_until": "2099-01-01T08:00:00+08:00"})
    authorization_id = UUID(saved["authorization_id"])

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return (deadline + timedelta(microseconds=elapsed_us)).astimezone(tz)

    monkeypatch.setattr(authorization, "datetime", FrozenDateTime)
    if elapsed_us < 0:
        assert client.get(url).json() == saved
        with engine.begin() as connection:
            assert authorization.require_generation_authorization(connection, course_id, video_id) == authorization_id
        authorization.require_provider_authorization(engine, video_id, authorization_id, "asr")
        return
    assert client.get(url).json() == {"authorization": None}
    with pytest.raises(authorization.ProcessingAuthorizationError, match="AUTHORIZATION_EXPIRED"), engine.begin() as conn:
        authorization.require_generation_authorization(conn, course_id, video_id)
    with pytest.raises(authorization.ProcessingAuthorizationError, match="AUTHORIZATION_EXPIRED"):
        authorization.require_provider_authorization(engine, video_id, authorization_id, "asr")


def test_disabled_teacher_cannot_reuse_existing_session(engine, scenario):
    client, teacher, course_id, video_id = scenario
    url = _url(course_id, video_id)
    _confirm(client, url)
    saved = _rows(engine)
    with engine.begin() as connection:
        connection.execute(models.users.update().where(models.users.c.id == teacher.id).values(is_active=False))
    _error(client.get(url), 401, "AUTH_REQUIRED")
    _error(client.post(url, headers=_HEADERS, json=_SCOPE), 401, "AUTH_REQUIRED")
    _error(client.delete(url, headers=_HEADERS), 401, "AUTH_REQUIRED")
    assert _rows(engine) == saved


def test_renewal_rolls_back_revocation_if_insert_fails(engine, scenario, monkeypatch):
    client, _, course_id, video_id = scenario
    url = _url(course_id, video_id)
    current = _confirm(client, url)
    with monkeypatch.context() as patch:
        patch.setattr(_TABLE, "insert", Mock(side_effect=sa.exc.SQLAlchemyError("fixture write failure")))
        _error(client.post(url, headers=_HEADERS, json=_SCOPE), 503, "VIDEO_SERVICE_UNAVAILABLE")
    assert client.get(url).json() == current
    assert _rows(engine)[0]["revoked_at"] is None


@pytest.mark.parametrize(("state", "code"), [
    ("missing", "AUTHORIZATION_MISSING"),
    ("revoked", "AUTHORIZATION_MISSING"),
    ("expired", "AUTHORIZATION_EXPIRED"),
    ("asr_only", "AUTHORIZATION_SCOPE_INSUFFICIENT"),
    ("different_purpose", "AUTHORIZATION_SCOPE_INSUFFICIENT"),
    ("legacy_purpose", "AUTHORIZATION_SCOPE_INSUFFICIENT"),
    ("missing_recipients", "AUTHORIZATION_SCOPE_INSUFFICIENT"),
])
def test_admission_blocks_generation_and_retry_without_provider_calls(engine, scenario, state, code):
    client, _, course_id, video_id = scenario
    url = _url(course_id, video_id)
    if state != "missing":
        scope = {
            "asr_only": {**_ASR_SCOPE, "purpose": _FULL_PURPOSE},
            "different_purpose": {**_SCOPE, "purpose": _SUBTITLE_PURPOSE},
        }.get(state, _SCOPE)
        _confirm(client, url, scope)
    if state == "legacy_purpose":
        with engine.begin() as connection:
            connection.execute(_TABLE.update().values(purpose=_LEGACY_PURPOSE))
        assert client.get(url).json()["purpose"] == _LEGACY_PURPOSE
    if state == "missing_recipients":
        with engine.begin() as connection:
            connection.execute(_TABLE.update().values(recipients=None))
        assert client.get(url).json()["recipients"] is None
    if state == "expired":
        _expire(engine)
    if state == "revoked":
        assert client.delete(url, headers=_HEADERS).status_code == 204

    saved_videos = _rows(engine, models.videos)
    start, retry, asr, llm = Mock(), Mock(), Mock(), Mock()
    for admit in (start, retry):
        with pytest.raises(authorization.ProcessingAuthorizationError) as result, engine.begin() as connection:
            admit(authorization.require_generation_authorization(connection, course_id, video_id))
            asr()
            llm()
        assert result.value.status_code == 409 and result.value.code == code
        admit.assert_not_called()
    asr.assert_not_called()
    llm.assert_not_called()
    assert _rows(engine, models.videos) == saved_videos


@pytest.mark.parametrize("interruption", [None, "revoke", "renew", "expire"])
def test_worker_checks_exact_authorization_before_each_call(engine, scenario, interruption):
    client, _, course_id, video_id = scenario
    url = _url(course_id, video_id)
    saved = _confirm(client, url)
    with engine.begin() as connection:
        authorization_id = authorization.require_generation_authorization(connection, course_id, video_id)
    assert authorization_id == UUID(saved["authorization_id"])
    asr = Mock(return_value="合成字幕")
    llm = Mock()
    authorization.require_provider_authorization(engine, video_id, authorization_id, "asr")
    subtitles = asr(b"fixture-audio")

    if interruption == "revoke":
        assert client.delete(url, headers=_HEADERS).status_code == 204
    elif interruption == "renew":
        assert _confirm(client, url)["authorization_id"] != saved["authorization_id"]
    elif interruption == "expire":
        _expire(engine)

    if interruption:
        with pytest.raises(authorization.ProcessingAuthorizationError) as result:
            authorization.require_provider_authorization(engine, video_id, authorization_id, "llm")
            llm(subtitles, language="zh")
        assert result.value.code == ("AUTHORIZATION_EXPIRED" if interruption == "expire" else "AUTHORIZATION_MISSING")
        llm.assert_not_called()
    else:
        authorization.require_provider_authorization(engine, video_id, authorization_id, "llm")
        llm(subtitles, language="zh")
        llm.assert_called_once_with("合成字幕", language="zh")
    asr.assert_called_once_with(b"fixture-audio")


def test_worker_cannot_use_partial_scope_for_llm_or_a_different_video(engine, scenario):
    client, teacher, course_id, video_id = scenario
    saved = _confirm(client, _url(course_id, video_id), _ASR_SCOPE)
    authorization_id = UUID(saved["authorization_id"])
    llm = Mock()
    authorization.require_provider_authorization(engine, video_id, authorization_id, "asr", purpose=_SUBTITLE_PURPOSE)
    with pytest.raises(authorization.ProcessingAuthorizationError, match="AUTHORIZATION_SCOPE_INSUFFICIENT"):
        authorization.require_provider_authorization(engine, video_id, authorization_id, "llm", purpose=_SUBTITLE_PURPOSE)
        llm()
    llm.assert_not_called()
    other_video = add_video(engine, course_id, teacher.id)
    _confirm(client, _url(course_id, other_video))
    with pytest.raises(authorization.ProcessingAuthorizationError, match="AUTHORIZATION_MISSING"):
        authorization.require_provider_authorization(engine, other_video, authorization_id, "asr")


@pytest.mark.parametrize("purpose", [_SUBTITLE_PURPOSE, _LEGACY_PURPOSE])
@pytest.mark.parametrize("service", ["asr", "llm"])
def test_outbound_checks_task_purpose_even_when_service_and_data_are_covered(engine, scenario, purpose, service):
    client, _, course_id, video_id = scenario
    saved = _confirm(client, _url(course_id, video_id), _SCOPE)
    authorization_id = UUID(saved["authorization_id"])
    with engine.begin() as connection:
        connection.execute(_TABLE.update().values(purpose=purpose))
    provider = Mock()
    with pytest.raises(authorization.ProcessingAuthorizationError, match="AUTHORIZATION_SCOPE_INSUFFICIENT"):
        authorization.require_provider_authorization(engine, video_id, authorization_id, service)
        provider()
    provider.assert_not_called()


def test_subtitle_only_purpose_never_allows_llm_even_with_complete_scope(engine, scenario):
    client, _, course_id, video_id = scenario
    saved = _confirm(client, _url(course_id, video_id), {**_SCOPE, "purpose": _SUBTITLE_PURPOSE})
    authorization_id = UUID(saved["authorization_id"])
    authorization.require_provider_authorization(engine, video_id, authorization_id, "asr", purpose=_SUBTITLE_PURPOSE)
    with pytest.raises(authorization.ProcessingAuthorizationError, match="AUTHORIZATION_SCOPE_INSUFFICIENT"):
        authorization.require_provider_authorization(engine, video_id, authorization_id, "llm", purpose=_SUBTITLE_PURPOSE)


def test_recipients_for_checks_video_revocation_renewal_expiry_and_legacy_null(engine, scenario, monkeypatch):
    client, teacher, course_id, video_id = scenario
    url = _url(course_id, video_id)
    deadline = datetime(2099, 1, 1, tzinfo=UTC)
    full = _confirm(client, url, {**_SCOPE, "valid_until": "2099-01-01T08:00:00+08:00"})
    full_id = UUID(full["authorization_id"])
    other_video = add_video(engine, course_id, teacher.id)

    with engine.connect() as db:
        assert authorization.recipients_for(db, video_id, full_id) == {"asr": "bailian", "llm": "tongji"}
        assert authorization.recipients_for(db, other_video, full_id) is None

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return current_time.astimezone(tz)

    with monkeypatch.context() as patch:
        patch.setattr(authorization, "datetime", FrozenDateTime)
        current_time = deadline - timedelta(microseconds=1)
        with engine.connect() as db:
            assert authorization.recipients_for(db, video_id, full_id) == {"asr": "bailian", "llm": "tongji"}
        current_time = deadline
        with engine.connect() as db:
            assert authorization.recipients_for(db, video_id, full_id) is None

    asr_only = _confirm(client, url, _ASR_SCOPE)
    asr_id = UUID(asr_only["authorization_id"])
    with engine.connect() as db:
        assert authorization.recipients_for(db, video_id, full_id) is None
        assert authorization.recipients_for(db, video_id, asr_id) == {"asr": "bailian"}

    with engine.begin() as db:
        db.execute(_TABLE.update().where(_TABLE.c.authorization_id == asr_id).values(recipients=None))
    with engine.connect() as db:
        assert authorization.recipients_for(db, video_id, asr_id) is None

    client.delete(url, headers=_HEADERS)
    with engine.connect() as db:
        assert authorization.recipients_for(db, video_id, asr_id) is None
