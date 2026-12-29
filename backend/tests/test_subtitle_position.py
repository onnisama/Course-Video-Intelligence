"""#31 / V3-04、B-06、V3-07：学生点击旧搜索结果时重新读取字幕起点。"""

from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from openapi_spec_validator.readers import read_from_filename
import pytest
import sqlalchemy as sa

from app import auth, auth_routes, courses, models, videos
from app.main import create_app
from tests.support import add_course, add_video
from tests.test_course_routes import COOKIE, sign_in
from tests.test_subtitle_review import ORIGIN, prepare

PATH = "/api/courses/{course_id}/videos/{video_id}/subtitle-segments/{segment_id}/position"


@pytest.fixture(params=["engine", pytest.param("postgres_engine", marks=pytest.mark.postgres)])
def published(request, monkeypatch):
    engine = request.getfixturevalue(request.param)
    c = prepare(engine)
    with engine.begin() as db:
        db.execute(models.chapters.update().where(models.chapters.c.chapter_id == c.chapter).values(
            confirmation="confirmed",
        ))
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    c.position = f"{c.url}/position"
    with TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        sign_in(client, engine, c.student)
        c.client = client
        yield c


def assert_error(response, status, code):
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"code": code}}


def assert_position(c, expected):
    response = c.client.get(c.position)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body == {"segment_id": str(c.segment), "start_seconds": expected}
    assert type(body["start_seconds"]) in (int, float)


def test_old_result_uses_republished_start_in_same_student_session(published):
    c = published
    assert_position(c, 118)
    base = f"/api/courses/{c.course}/videos/{c.video}"
    with TestClient(c.client.app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as reviewer:
        sign_in(reviewer, c.engine, c.ta)
        edit = reviewer.patch(c.url, json={
            "expected_version": 2, "start_seconds": 121, "end_seconds": 123.5,
            "acknowledge_access_suspension": True,
        })
        assert edit.status_code == 200 and edit.json()["access_suspended"]
        assert_error(c.client.get(c.position), 404, "VIDEO_NOT_FOUND")
        assert_error(c.client.get(f"{base}/playback", headers={"Range": "bytes=0-99"}), 404, "VIDEO_NOT_FOUND")
        sign_in(reviewer, c.engine, c.teacher)
        confirm = reviewer.post(f"{base}/review/confirmations", json={
            "target_type": "subtitle_segment", "confirm_all": True,
            "expected_content_version": edit.json()["content_version"],
        })
        assert confirm.status_code == 200
        assert_error(c.client.get(c.position), 404, "VIDEO_NOT_FOUND")
        assert reviewer.post(f"{base}/publication").status_code == 200

    assert_position(c, 121)
    assert c.client.get(c.position, params={"start_seconds": 118}).json()["start_seconds"] == 121


def test_session_and_course_role_are_checked_on_every_click(published):
    c = published
    assert_position(c, 118)
    courses.revoke_course_role(c.engine, c.course, c.student.id)
    assert_error(c.client.get(c.position), 403, "FORBIDDEN")
    auth.revoke_session(c.engine, c.client.cookies[COOKIE])
    assert_error(c.client.get(c.position), 401, "AUTH_REQUIRED")
    c.client.cookies.clear()
    assert_error(c.client.get(c.position), 401, "AUTH_REQUIRED")
    for actor in (c.teacher, c.ta):
        sign_in(c.client, c.engine, actor)
        assert_error(c.client.get(c.position), 403, "FORBIDDEN")


def test_video_and_target_visibility_take_precedence_over_timestamps(published):
    c = published
    other_course = add_course(c.engine, c.teacher)
    foreign = add_video(c.engine, other_course, c.teacher.id, status="published")
    draft = add_video(c.engine, c.course, c.teacher.id)
    other = add_video(c.engine, c.course, c.teacher.id, status="published")

    def get(course, video, segment):
        return c.client.get(PATH.format(course_id=course, video_id=video, segment_id=segment))

    assert_error(get(other_course, foreign, c.segment), 403, "FORBIDDEN")
    for video in (foreign, draft, uuid4()):
        assert_error(get(c.course, video, c.segment), 404, "VIDEO_NOT_FOUND")
    assert_error(get(c.course, other, c.segment), 404, "TARGET_NOT_FOUND")
    assert_error(get(c.course, c.video, uuid4()), 404, "TARGET_NOT_FOUND")
    with c.engine.begin() as db:
        db.execute(models.subtitle_segments.update().where(models.subtitle_segments.c.segment_id == c.segment)
                   .values(confirmation="pending"))
    assert_error(c.client.get(c.position), 404, "TARGET_NOT_FOUND")


def test_position_preserves_zero_and_fractional_seconds_and_rejects_invalid_duration(published):
    c = published
    for start in ("0", "0.001", "118.375"):
        with c.engine.begin() as db:
            db.execute(models.subtitle_segments.update().where(models.subtitle_segments.c.segment_id == c.segment)
                       .values(start_seconds=Decimal(start)))
        assert_position(c, float(start))
    for duration in (None, 0, Decimal("118.375"), 100):
        with c.engine.begin() as db:
            db.execute(models.videos.update().where(models.videos.c.video_id == c.video)
                       .values(duration_seconds=duration))
        assert_error(c.client.get(c.position), 409, "INVALID_POSITION")


@pytest.mark.parametrize("start", [None, "invalid", Decimal("-0.001"), Decimal("NaN"), Decimal("Infinity")])
def test_invalid_stored_start_cannot_fall_back_to_zero(start):
    with pytest.raises(videos.PositionError) as exc:
        videos._position_seconds(start, Decimal(3600))
    assert (exc.value.status_code, exc.value.code) == (409, "INVALID_POSITION")


@pytest.mark.postgres
def test_numeric_position_must_remain_in_bounds_after_json_conversion(postgres_engine, monkeypatch):
    c = prepare(postgres_engine)
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: postgres_engine)
    with TestClient(create_app(), base_url=ORIGIN) as client:
        sign_in(client, postgres_engine, c.student)
        for start, duration in (("1e-1000", "120"), ("119.99999999999999999999", "120"), ("118", "1e1000")):
            with postgres_engine.begin() as db:
                db.execute(models.subtitle_segments.update().where(models.subtitle_segments.c.segment_id == c.segment)
                           .values(start_seconds=Decimal(start)))
                db.execute(models.videos.update().where(models.videos.c.video_id == c.video)
                           .values(duration_seconds=Decimal(duration)))
            assert_error(client.get(f"{c.url}/position"), 409, "INVALID_POSITION")


def test_invalid_id_and_read_failure_have_safe_responses(published, monkeypatch):
    c = published
    for value in (c.course, c.video, c.segment):
        assert_error(c.client.get(c.position.replace(str(value), "invalid")), 422, "INVALID_REQUEST")

    def unavailable(*args):
        raise sa.exc.SQLAlchemyError("internal database details")

    monkeypatch.setattr(videos, "published_subtitle_position", unavailable)
    assert_error(c.client.get(c.position), 503, "VIDEO_SERVICE_UNAVAILABLE")


def test_subtitle_position_openapi_agrees_with_runtime():
    path = Path(__file__).resolve().parents[2] / "docs/design/openapi.yaml"
    for spec in (read_from_filename(str(path))[0], create_app().openapi()):
        operation = spec["paths"][PATH]["get"]
        assert operation["operationId"] == "getPublishedSubtitlePosition"
        assert operation["security"] == [{"SessionCookie": []}]
        assert "requestBody" not in operation
        responses = operation["responses"]
        assert set(responses) == {"200", "401", "403", "404", "409", "422", "503"}
        schema = responses["200"]["content"]["application/json"]["schema"]
        assert schema["$ref"] == "#/components/schemas/PublishedSubtitlePosition"
        model = spec["components"]["schemas"]["PublishedSubtitlePosition"]
        assert set(model["required"]) == set(model["properties"]) == {"segment_id", "start_seconds"}
        assert model["properties"]["segment_id"]["format"] == "uuid"
        assert model["properties"]["start_seconds"]["type"] == "number"
        assert model["properties"]["start_seconds"]["minimum"] == 0
