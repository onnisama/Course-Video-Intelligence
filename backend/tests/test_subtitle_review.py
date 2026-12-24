"""#15、#16。隔离的审核表契约夹具不注册到生产模型，不接管 C、D 的迁移。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
import json
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa

from app import auth_routes, courses, models, subtitle_review as review, videos
from app.main import create_app
from tests.support import add_course, add_member, add_user, add_video

ORIGIN = "http://127.0.0.1:5173"
EDIT = {"expected_version": 2, "text": "偏微分方程式", "acknowledge_access_suspension": True}


def review_schema():
    data = sa.MetaData()
    for table in (models.users, models.courses, models.course_members, models.videos):
        table.to_metadata(data)
    video = data.tables["videos"]
    for name, kind in (("content_version", sa.Integer), ("published_at", sa.DateTime(timezone=True)),
                       ("duration_seconds", sa.Numeric)):
        if name not in video.c:
            video.append_column(sa.Column(name, kind))
    sa.Table(
        "subtitle_segments", data,
        sa.Column("segment_id", sa.Uuid, primary_key=True), sa.Column("video_id", sa.Uuid),
        sa.Column("generation_task_id", sa.Uuid), sa.Column("sequence_no", sa.Integer),
        sa.Column("text", sa.Text), sa.Column("start_seconds", sa.Numeric), sa.Column("end_seconds", sa.Numeric),
        sa.Column("version", sa.Integer), sa.Column("confirmation", sa.Text),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
    )
    sa.Table("chapters", data, sa.Column("video_id", sa.Uuid), sa.Column("confirmation", sa.Text))
    sa.Table(
        "revision_logs", data, sa.Column("revision_id", sa.Uuid, primary_key=True),
        sa.Column("segment_id", sa.Uuid), sa.Column("video_id", sa.Uuid), sa.Column("chapter_id", sa.Uuid),
        sa.Column("operator_id", sa.Uuid), sa.Column("action", sa.Text), sa.Column("operated_at", sa.DateTime(timezone=True)),
        sa.Column("old_value", sa.JSON), sa.Column("new_value", sa.JSON),
    )
    return data


@pytest.fixture(autouse=True)
def isolated_review_tables(monkeypatch):
    # 在 engine 和 postgres_engine 建表前替换，仅在本测试文件内生效。
    monkeypatch.setattr(models, "metadata", review_schema())


def prepare(engine):
    data = models.metadata
    teacher = add_user(engine, "review-teacher", can_create_course=True)
    course = add_course(engine, teacher)
    ta = add_member(engine, course, courses.CourseRole.TA, teacher)
    student = add_member(engine, course, courses.CourseRole.STUDENT, teacher)
    video = add_video(engine, course, teacher.id, status="published")
    segment, batch = uuid4(), uuid4()
    now = datetime.now(UTC)
    tables = data.tables
    with engine.begin() as db:
        db.execute(tables["videos"].update().values(content_version=7, published_at=now, duration_seconds=3600))
        db.execute(tables["subtitle_segments"].insert().values(
            segment_id=segment, video_id=video, generation_task_id=batch, sequence_no=1, text="偏微分方程",
            start_seconds=118, end_seconds=120, version=2, updated_at=now, confirmation="confirmed",
        ))
        db.execute(tables["chapters"].insert(), [
            {"video_id": video, "confirmation": "pending"}, {"video_id": uuid4(), "confirmation": "pending"},
        ])
    return SimpleNamespace(
        engine=engine, tables=tables, teacher=teacher, ta=ta, student=student, actor=ta, batch=batch,
        course=course, video=video, segment=segment, url=f"/api/courses/{course}/videos/{video}/subtitle-segments/{segment}",
    )


@pytest.fixture
def case(engine, monkeypatch):
    c = prepare(engine)
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    monkeypatch.setattr(auth_routes, "require_authenticated_session",
                        lambda _: auth_routes.AuthenticatedSession(c.actor, engine))
    with TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        c.client = client
        yield c


def read(case, table):
    with case.engine.connect() as db:
        return db.execute(sa.select(case.tables[table])).mappings().all()


def snapshot(case):
    return [read(case, name) for name in ("subtitle_segments", "videos", "revision_logs")]


def test_missing_session_and_unavailable_review_dependencies(engine, monkeypatch):
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    path = f"/api/courses/{uuid4()}/videos/{uuid4()}/subtitle-segments/{uuid4()}"
    with TestClient(create_app(), base_url=ORIGIN) as http:
        response = http.patch(path, headers={"Origin": ORIGIN}, json=EDIT)
        assert response.status_code == 401 and response.json()["detail"]["code"] == "AUTH_REQUIRED"

    data = sa.MetaData()
    models.videos.to_metadata(data)
    monkeypatch.setattr(models, "metadata", data)
    with pytest.raises(review.EditError) as exc:
        review.save_subtitle(engine, uuid4(), uuid4(), uuid4(), uuid4(), review.SubtitleEdit(**EDIT))
    assert exc.value.status_code == 503 and exc.value.detail["code"] == "VIDEO_SERVICE_UNAVAILABLE"


def test_published_edit_suspends_access_preserves_id_and_records_original(case):
    c = case
    original = read(c, "videos")[0]
    assert videos.published_video_storage_key(c.engine, c.course, c.video)
    rejected = c.client.patch(c.url, json={**EDIT, "acknowledge_access_suspension": False})
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["code"] == "ACCESS_SUSPENSION_NOT_ACKNOWLEDGED"
    result = c.client.patch(c.url, json={**EDIT, "start_seconds": 121, "end_seconds": 123.5})
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    saved = result.json()
    assert saved["content_version"] == 8 and saved["access_suspended"]
    assert saved["unconfirmed"] == {"subtitle_segment": 1, "chapter": 1}
    item = saved["segment"]
    assert item["segment_id"] == str(c.segment) and item["version"] == 3 and item["confirmation"] == "pending"
    assert (item["text"], item["start_seconds"], item["end_seconds"]) == ("偏微分方程式", 121, 123.5)
    assert read(c, "subtitle_segments")[0]["generation_task_id"] == c.batch
    video = read(c, "videos")[0]
    assert video["video_status"] == "pending_review" and video["published_at"] == original["published_at"]
    assert videos.list_published_videos(c.engine, c.course) == []
    c.actor = c.student
    assert c.client.get(f"/api/courses/{c.course}/videos/{c.video}/playback").status_code == 404
    log, = read(c, "revision_logs")
    assert log["old_value"] == {
        "text": "偏微分方程", "start_seconds": 118, "end_seconds": 120, "version": 2, "confirmation": "confirmed",
    }
    assert log["new_value"] == {
        "text": "偏微分方程式", "start_seconds": 121, "end_seconds": 123.5, "version": 3, "confirmation": "pending",
    }
    assert log["operator_id"] == c.ta.id and log["operated_at"] and log["action"] == "edit"
    assert log["segment_id"] == c.segment and log["video_id"] is None and log["chapter_id"] is None


def test_teacher_and_ta_edit_pending_and_detect_conflict(case):
    c = case
    first = c.client.patch(c.url, json={**EDIT, "text": "  偏微分方程式 "}).json()
    assert first["segment"]["text"] == "偏微分方程式"
    c.actor = c.teacher
    conflict = c.client.patch(c.url, json={"expected_version": 2, "text": "旧副本"})
    assert conflict.status_code == 409
    assert conflict.json()["detail"] == {"code": "CONTENT_CONFLICT", "current": first["segment"]}
    second = c.client.patch(c.url, json={"expected_version": 3, "start_seconds": 0, "end_seconds": 3600}).json()
    assert second["segment"]["text"] == "偏微分方程式"
    assert not second["access_suspended"] and second["content_version"] == 9
    assert second["unconfirmed"]["subtitle_segment"] == 1
    logs = read(c, "revision_logs")
    assert len(logs) == 2
    by_version = {log["new_value"]["version"]: log for log in logs}
    assert by_version[3]["old_value"] == {"text": "偏微分方程", "version": 2, "confirmation": "confirmed"}
    assert by_version[3]["new_value"] == {"text": "偏微分方程式", "version": 3, "confirmation": "pending"}
    assert by_version[4]["old_value"] == {"start_seconds": 118, "end_seconds": 120, "version": 3}
    assert by_version[4]["new_value"] == {"start_seconds": 0, "end_seconds": 3600, "version": 4}


@pytest.mark.parametrize(("field", "old", "new"), [("start_seconds", 118, 117.5), ("end_seconds", 120, 121)])
def test_edit_logs_only_changed_endpoint_and_omits_normalized_text(case, field, old, new):
    body = {**EDIT, "text": "  偏微分方程  ", "start_seconds": 118, "end_seconds": 120, field: new}
    response = case.client.patch(case.url, json=body)
    assert response.status_code == 200
    assert response.json()["segment"][field] == new
    log, = read(case, "revision_logs")
    assert log["old_value"] == {field: old, "version": 2, "confirmation": "confirmed"}
    assert log["new_value"] == {field: new, "version": 3, "confirmation": "pending"}


@pytest.mark.parametrize("change", [
    {"text": ""}, {"text": "　 "}, {"text": "\x00"}, {"text": None}, {"text": "偏微分方程"},
    {"expected_version": True}, {"start_seconds": 0}, {"end_seconds": 1},
    {"start_seconds": None, "end_seconds": None}, {"start_seconds": "NaN", "end_seconds": 1},
    {"acknowledge_access_suspension": 1}, {"video_id": "other"},
])
def test_invalid_input_does_not_write(case, change):
    before = snapshot(case)
    response = case.client.patch(case.url, json={**EDIT, **change})
    assert response.status_code == 422 and response.json()["detail"]["code"] == "INVALID_REQUEST"
    assert snapshot(case) == before


def patch_escaped_text(case, text):
    # 让 JSON 解码器处理代理项，避免 HTTP 客户端在发出请求前就尝试编码非法文本。
    body = json.dumps({**EDIT, "text": text}, ensure_ascii=True)
    return case.client.patch(case.url, content=body, headers={"Content-Type": "application/json"})


@pytest.mark.parametrize("text", ["\ud800", "字幕\udfff示例"], ids=["lone-high", "lone-low"])
def test_unpaired_surrogate_rejected_without_writes(case, text):
    before = snapshot(case)
    response = patch_escaped_text(case, text)
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "INVALID_REQUEST"}}
    assert response.headers["cache-control"] == "no-store"
    assert snapshot(case) == before


def test_valid_surrogate_pair_round_trips_in_subtitle_and_revision(case):
    text = "字幕示例📖"
    response = patch_escaped_text(case, text)
    assert response.status_code == 200
    assert response.json()["segment"]["text"] == text
    assert read(case, "subtitle_segments")[0]["text"] == text
    log, = read(case, "revision_logs")
    assert log["new_value"]["text"] == text


@pytest.mark.parametrize(("start", "end"), [(-1, 1), (3, 3), (3, 2), (100, 3600.1)])
def test_invalid_time_includes_duration(case, start, end):
    before = snapshot(case)
    response = case.client.patch(case.url, json={**EDIT, "start_seconds": start, "end_seconds": end})
    assert response.status_code == 422
    assert response.json()["detail"]["video_duration_seconds"] == 3600
    assert snapshot(case) == before


@pytest.mark.parametrize(("version", "acknowledge"), [(2, False), (1, True), (1, False)])
def test_invalid_time_precedes_suspension_and_version_checks(case, version, acknowledge):
    before = snapshot(case)
    response = case.client.patch(case.url, json={
        "expected_version": version, "acknowledge_access_suspension": acknowledge,
        "start_seconds": 118, "end_seconds": 3601,
    })
    assert response.status_code == 422
    assert response.json()["detail"] == {"code": "INVALID_REQUEST", "video_duration_seconds": 3600}
    assert snapshot(case) == before


def test_invalid_time_does_not_expose_duration_before_access_and_target_checks(case):
    before = snapshot(case)
    invalid_time = {"expected_version": 2, "start_seconds": 118, "end_seconds": 3601}
    missing = case.client.patch(case.url.replace(str(case.segment), str(uuid4())), json=invalid_time)
    assert missing.status_code == 404 and missing.json()["detail"] == {"code": "SEGMENT_NOT_FOUND"}
    case.actor = case.student
    denied = case.client.patch(case.url, json=invalid_time)
    assert denied.status_code == 403 and denied.json()["detail"] == {"code": "FORBIDDEN"}
    assert snapshot(case) == before


def test_unchanged_text_does_not_hide_stale_version(case):
    before = snapshot(case)
    response = case.client.patch(case.url, json={**EDIT, "expected_version": 1, "text": "偏微分方程"})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "CONTENT_CONFLICT"
    assert snapshot(case) == before


def test_forbidden_save_logged_once_and_no_leak(case, caplog):
    case.actor = case.student
    before = snapshot(case)
    response = case.client.patch(case.url, json=EDIT)
    assert response.status_code == 403 and response.json() == {"detail": {"code": "FORBIDDEN"}}
    assert response.headers["cache-control"] == "no-store"
    assert caplog.text.count("subtitle_edit_forbidden") == 1 and "偏微分" not in caplog.text
    assert str(case.segment) in caplog.text
    assert snapshot(case) == before


def test_origin_course_target_and_draft_checks(case):
    c = case
    assert c.client.patch(c.url, headers={"Origin": "https://other.invalid"}, json=EDIT).status_code == 403
    for ident, status in ((c.course, 403), (c.video, 404), (c.segment, 404)):
        resp = c.client.patch(c.url.replace(str(ident), str(uuid4())), json=EDIT)
        assert resp.status_code == status and set(resp.json()["detail"]) == {"code"}
    with c.engine.begin() as db:
        db.execute(models.videos.update().values(video_status="draft"))
    assert c.client.patch(c.url, json=EDIT).json()["detail"]["code"] == "CONTENT_NOT_READY"
    assert not read(c, "revision_logs")


def test_revision_failure_rolls_back_entire_save(case):
    with case.engine.begin() as db:
        db.exec_driver_sql("CREATE TRIGGER stop_log BEFORE INSERT ON revision_logs BEGIN SELECT RAISE(ABORT, 'fail'); END")
    before = snapshot(case)
    response = case.client.patch(case.url, json=EDIT)
    assert response.status_code == 503
    assert snapshot(case) == before


@pytest.mark.postgres
def test_two_reviewers_cannot_overwrite_same_version(postgres_engine):
    c = prepare(postgres_engine)
    ready = Barrier(2)

    def save(actor):
        ready.wait(timeout=10)
        try:
            return review.save_subtitle(c.engine, c.course, c.video, c.segment, actor.id,
                                        review.SubtitleEdit(**{**EDIT, "text": actor.username})).segment.text
        except review.EditError as exc:
            return exc.detail["code"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, [c.teacher, c.ta]))
    winner = read(c, "subtitle_segments")[0]
    assert winner["version"] == 3 and sorted(results) == sorted(["CONTENT_CONFLICT", winner["text"]])
    assert read(c, "videos")[0]["content_version"] == 8
    log, = read(c, "revision_logs")
    assert log["old_value"] == {"text": "偏微分方程", "version": 2, "confirmation": "confirmed"}
    assert log["new_value"] == {"text": winner["text"], "version": 3, "confirmation": "pending"}


def test_segment_timestamp_converts_offset_to_utc():
    at = datetime(2026, 12, 24, 10, 30, tzinfo=timezone(timedelta(hours=8)))
    item = review.Segment(
        segment_id=uuid4(), sequence_no=1, text="时间示例", start_seconds=0, end_seconds=2,
        version=1, confirmation="pending", updated_at=at,
    )
    assert item.model_dump(mode="json")["updated_at"] == "2026-12-24T02:30:00Z"


def test_edit_openapi_includes_details_and_no_store():
    spec = create_app().openapi()
    path = "/api/courses/{course_id}/videos/{video_id}/subtitle-segments/{segment_id}"
    responses = spec["paths"][path]["patch"]["responses"]
    for status in ("200", "401", "403", "404", "409", "422", "503"):
        assert responses[status]["headers"]["Cache-Control"]["schema"]["const"] == "no-store"
    for status in ("403", "404", "409", "422"):
        schema = responses[status]["content"]["application/json"]["schema"]
        assert schema["$ref"] == "#/components/schemas/SubtitleEditError"
    detail = spec["components"]["schemas"]["SubtitleEditDetail"]
    assert {"code", "current", "video_duration_seconds"} <= detail["properties"].keys()
