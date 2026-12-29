"""#15、#16、#104。字幕校对单元测试、跨模块边界守卫与并发回归。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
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

_PROD_METADATA = models.metadata


def review_schema():
    """保留给 review_browser 等外部测试复用的生产表元数据入口，避免 to_metadata 丢失方言条件约束。"""
    return _PROD_METADATA


def prepare(engine):
    data = models.metadata
    teacher = add_user(engine, "review-teacher", can_create_course=True)
    course = add_course(engine, teacher)
    ta = add_member(engine, course, courses.CourseRole.TA, teacher)
    student = add_member(engine, course, courses.CourseRole.STUDENT, teacher)
    video = add_video(engine, course, teacher.id, status="published")
    auth_id, segment, chapter, batch = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    tables = data.tables
    with engine.begin() as db:
        db.execute(
            tables["videos"].update()
            .where(tables["videos"].c.video_id == video)
            .values(content_version=7, published_at=now, duration_seconds=Decimal("3600"))
        )
        db.execute(tables["external_processing_authorizations"].insert().values(
            authorization_id=auth_id, video_id=video, confirmed_by=teacher.id, confirmed_at=now,
            services=["asr", "llm"], data_categories=["audio", "subtitle_text"],
            purpose="subtitle_and_chapter_generation",
        ))
        db.execute(tables["generation_tasks"].insert().values(
            task_id=batch, video_id=video, attempt_no=1, progress="succeeded",
            authorization_id=auth_id, started_at=now, finished_at=now,
        ))
        db.execute(tables["subtitle_segments"].insert().values(
            segment_id=segment, video_id=video, generation_task_id=batch, sequence_no=1, text="偏微分方程",
            start_seconds=Decimal("118"), end_seconds=Decimal("120"), version=2, updated_at=now,
            confirmation="confirmed",
        ))
        db.execute(tables["chapters"].insert().values(
            chapter_id=chapter, video_id=video, generation_task_id=batch, sequence_no=1,
            title="第一章", summary="偏微分方程基础", start_seconds=Decimal("0"), end_seconds=Decimal("600"),
            confirmation="pending", version=1, updated_at=now,
        ))
    return SimpleNamespace(
        engine=engine, tables=tables, teacher=teacher, ta=ta, student=student, actor=ta,
        auth_id=auth_id, batch=batch, chapter=chapter, course=course, video=video, segment=segment,
        url=f"/api/courses/{course}/videos/{video}/subtitle-segments/{segment}",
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


def test_unconfirmed_counts_ignore_other_videos(case):
    c = case
    other_video = add_video(c.engine, c.course, c.teacher.id, status="pending_review")
    other_auth, other_batch = uuid4(), uuid4()
    now = datetime.now(UTC)
    with c.engine.begin() as db:
        db.execute(c.tables["external_processing_authorizations"].insert().values(
            authorization_id=other_auth, video_id=other_video, confirmed_by=c.teacher.id, confirmed_at=now,
            services=["asr", "llm"], data_categories=["audio", "subtitle_text"], purpose="other",
        ))
        db.execute(c.tables["generation_tasks"].insert().values(
            task_id=other_batch, video_id=other_video, attempt_no=1, progress="succeeded",
            authorization_id=other_auth, started_at=now, finished_at=now,
        ))
        db.execute(c.tables["subtitle_segments"].insert().values(
            segment_id=uuid4(), video_id=other_video, generation_task_id=other_batch, sequence_no=1,
            text="其他视频字幕", start_seconds=Decimal("0"), end_seconds=Decimal("10"),
            version=1, confirmation="pending", updated_at=now,
        ))
        db.execute(c.tables["chapters"].insert().values(
            chapter_id=uuid4(), video_id=other_video, generation_task_id=other_batch, sequence_no=1,
            title="其他视频章节", summary="摘要", start_seconds=Decimal("0"), end_seconds=Decimal("10"),
            version=1, confirmation="pending", updated_at=now,
        ))
    resp = c.client.patch(c.url, json=EDIT)
    assert resp.status_code == 200
    assert resp.json()["unconfirmed"] == {"subtitle_segment": 1, "chapter": 1}


@pytest.mark.parametrize("latest_progress", ["processing", "failed"])
def test_latest_attempt_not_succeeded_rejected_without_writes(case, latest_progress):
    c = case
    now = datetime.now(UTC)
    with c.engine.begin() as db:
        db.execute(c.tables["generation_tasks"].insert().values(
            task_id=uuid4(),
            video_id=c.video,
            attempt_no=2,
            progress=latest_progress,
            failure_reason="处理失败" if latest_progress == "failed" else None,
            authorization_id=c.auth_id,
            started_at=now,
            finished_at=now if latest_progress == "failed" else None,
        ))
    before = snapshot(c)
    resp = c.client.patch(c.url, json=EDIT)
    assert resp.status_code == 409
    assert resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    assert resp.headers["cache-control"] == "no-store"
    assert snapshot(c) == before


@pytest.mark.parametrize("scenario", ["mixed_segments", "mixed_chapters", "empty_chapters"])
def test_mixed_batch_or_missing_content_rejected_without_writes(case, scenario):
    c = case
    attempt2 = uuid4()
    now = datetime.now(UTC)
    with c.engine.begin() as db:
        if scenario == "empty_chapters":
            db.execute(c.tables["chapters"].delete().where(c.tables["chapters"].c.video_id == c.video))
        else:
            db.execute(c.tables["generation_tasks"].insert().values(
                task_id=attempt2, video_id=c.video, attempt_no=2, progress="succeeded",
                authorization_id=c.auth_id, started_at=now, finished_at=now,
            ))
            if scenario == "mixed_segments":
                # 仅把章节迁到 attempt 2，字幕仍残留 attempt 1（混批）
                db.execute(
                    c.tables["chapters"].update()
                    .where(c.tables["chapters"].c.video_id == c.video)
                    .values(generation_task_id=attempt2)
                )
            else:
                # 仅把字幕迁到 attempt 2，章节仍残留 attempt 1（混批）
                db.execute(
                    c.tables["subtitle_segments"].update()
                    .where(c.tables["subtitle_segments"].c.video_id == c.video)
                    .values(generation_task_id=attempt2)
                )
    before = snapshot(c)
    resp = c.client.patch(c.url, json=EDIT)
    assert resp.status_code == 409
    assert resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    assert resp.headers["cache-control"] == "no-store"
    assert snapshot(c) == before


@pytest.mark.parametrize("bad_duration", [None, Decimal("0"), Decimal("1e1000"), Decimal("1e-1000")])
def test_invalid_video_duration_rejected_without_float_overflow(case, bad_duration):
    c = case
    with c.engine.begin() as db:
        db.execute(
            c.tables["videos"].update()
            .where(c.tables["videos"].c.video_id == c.video)
            .values(duration_seconds=bad_duration)
        )
    before = snapshot(c)
    for body in (EDIT, {**EDIT, "start_seconds": 0, "end_seconds": 10}):
        resp = c.client.patch(c.url, json=body)
        assert resp.status_code == 409
        assert resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
        assert resp.headers["cache-control"] == "no-store"
    assert snapshot(c) == before


@pytest.mark.parametrize("bad_duration", [Decimal("-5"), Decimal("NaN"), Decimal("Infinity")])
def test_unconstrained_nonfinite_or_negative_duration_rejected(monkeypatch, bad_duration):
    """即使底层库绕过约束写入负数或非有限时长，也统一返回 409 CONTENT_NOT_READY。"""
    data = sa.MetaData()
    for table in (models.users, models.courses, models.course_members):
        table.to_metadata(data)
    sa.Table(
        "videos", data,
        sa.Column("video_id", sa.Uuid, primary_key=True), sa.Column("course_id", sa.Uuid),
        sa.Column("uploaded_by", sa.Uuid), sa.Column("title", sa.Text), sa.Column("original_filename", sa.Text),
        sa.Column("uploaded_at", sa.DateTime(timezone=True)), sa.Column("video_status", sa.Text),
        sa.Column("size_bytes", sa.BigInteger), sa.Column("media_type", sa.Text), sa.Column("storage_key", sa.Text),
        sa.Column("duration_seconds", sa.Text), sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("content_version", sa.Integer),
    )
    sa.Table(
        "generation_tasks", data,
        sa.Column("task_id", sa.Uuid, primary_key=True), sa.Column("video_id", sa.Uuid),
        sa.Column("attempt_no", sa.Integer), sa.Column("progress", sa.Text),
    )
    sa.Table(
        "subtitle_segments", data,
        sa.Column("segment_id", sa.Uuid, primary_key=True), sa.Column("video_id", sa.Uuid),
        sa.Column("generation_task_id", sa.Uuid), sa.Column("sequence_no", sa.Integer),
        sa.Column("text", sa.Text), sa.Column("start_seconds", sa.Text), sa.Column("end_seconds", sa.Text),
        sa.Column("version", sa.Integer), sa.Column("confirmation", sa.Text),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
    )
    sa.Table(
        "chapters", data,
        sa.Column("chapter_id", sa.Uuid, primary_key=True), sa.Column("video_id", sa.Uuid),
        sa.Column("generation_task_id", sa.Uuid), sa.Column("confirmation", sa.Text),
    )
    sa.Table(
        "revision_logs", data,
        sa.Column("revision_id", sa.Uuid, primary_key=True), sa.Column("segment_id", sa.Uuid),
        sa.Column("operator_id", sa.Uuid), sa.Column("action", sa.Text),
        sa.Column("operated_at", sa.DateTime(timezone=True)),
        sa.Column("old_value", sa.JSON), sa.Column("new_value", sa.JSON),
    )
    eng = sa.create_engine("sqlite+pysqlite://")
    try:
        data.create_all(eng)
        monkeypatch.setattr(models, "metadata", data)
        now = datetime.now(UTC)
        course_id, video_id, batch_id, seg_id, actor_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
        with eng.begin() as db:
            db.execute(data.tables["videos"].insert().values(
                video_id=video_id, course_id=course_id, uploaded_by=actor_id, title="t",
                original_filename="t.mp4", uploaded_at=now, video_status="pending_review",
                size_bytes=1, media_type="video/mp4", storage_key="k",
                duration_seconds=str(bad_duration), content_version=0,
            ))
            db.execute(data.tables["generation_tasks"].insert().values(
                task_id=batch_id, video_id=video_id, attempt_no=1, progress="succeeded",
            ))
            db.execute(data.tables["subtitle_segments"].insert().values(
                segment_id=seg_id, video_id=video_id, generation_task_id=batch_id, sequence_no=1,
                text="原文", start_seconds="0", end_seconds="10", version=1, confirmation="pending", updated_at=now,
            ))
            db.execute(data.tables["chapters"].insert().values(
                chapter_id=uuid4(), video_id=video_id, generation_task_id=batch_id, confirmation="pending",
            ))
        with pytest.raises(review.EditError) as exc:
            review.save_subtitle(
                eng, course_id, video_id, seg_id, actor_id,
                review.SubtitleEdit(expected_version=1, start_seconds=0, end_seconds=5),
            )
        assert exc.value.status_code == 409 and exc.value.detail == {"code": "CONTENT_NOT_READY"}
    finally:
        eng.dispose()


@pytest.mark.parametrize(
    ("bad_start", "bad_end", "conflict_serializable"),
    [
        (Decimal("3500"), Decimal("3605"), True),
        (Decimal("0"), Decimal("1e1000"), False),
    ],
)
def test_corrupted_segment_time_blocks_text_only_edit_and_allows_repair(
    case, bad_start, bad_end, conflict_serializable,
):
    c = case
    with c.engine.begin() as db:
        db.execute(
            c.tables["videos"].update()
            .where(c.tables["videos"].c.video_id == c.video)
            .values(video_status="pending_review")
        )
        db.execute(
            c.tables["subtitle_segments"].update()
            .where(c.tables["subtitle_segments"].c.segment_id == c.segment)
            .values(start_seconds=bad_start, end_seconds=bad_end)
        )

    before = snapshot(c)
    # 1) 纯改文本不修时间 -> 409 CONTENT_NOT_READY 且不落库
    text_only = c.client.patch(c.url, json={"expected_version": 2, "text": "仅改文本不应通过"})
    assert text_only.status_code == 409
    assert text_only.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    assert text_only.headers["cache-control"] == "no-store"
    assert snapshot(c) == before

    # 2) 版本冲突：有限旧值返回 CONTENT_CONFLICT 附 current，极端不可序列化值返回 CONTENT_NOT_READY
    stale = c.client.patch(c.url, json={"expected_version": 99, "start_seconds": 3500, "end_seconds": 3600})
    assert stale.status_code == 409
    assert stale.headers["cache-control"] == "no-store"
    if conflict_serializable:
        assert stale.json()["detail"]["code"] == "CONTENT_CONFLICT"
        assert stale.json()["detail"]["current"]["end_seconds"] == 3605.0
    else:
        assert stale.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    assert snapshot(c) == before

    # 3) 合法新起止时间直接修复并留痕，随后读稿—确认—提交审核—发布全链路畅通
    repaired = c.client.patch(c.url, json={"expected_version": 2, "start_seconds": 3500, "end_seconds": 3600})
    assert repaired.status_code == 200
    assert repaired.headers["cache-control"] == "no-store"
    seg = repaired.json()["segment"]
    assert (seg["start_seconds"], seg["end_seconds"], seg["version"]) == (3500.0, 3600.0, 3)

    log, = read(c, "revision_logs")
    assert log["new_value"]["end_seconds"] == 3600.0
    if bad_end == Decimal("3605"):
        assert log["old_value"] == {"end_seconds": 3605.0, "version": 2, "confirmation": "confirmed"}
        assert log["new_value"] == {"end_seconds": 3600.0, "version": 3, "confirmation": "pending"}
    else:
        assert isinstance(log["old_value"]["end_seconds"], str)

    base = f"/api/courses/{c.course}/videos/{c.video}"
    assert c.client.get(f"{base}/review").status_code == 200
    assert c.client.post(f"{base}/review/submissions").status_code == 201
    for target_type in ("subtitle_segment", "chapter"):
        conf = c.client.post(
            f"{base}/review/confirmations",
            json={"target_type": target_type, "confirm_all": True, "expected_content_version": 8},
        )
        assert conf.status_code == 200
    c.actor = c.teacher
    pub = c.client.post(f"{base}/publication")
    assert pub.status_code == 200 and pub.json()["video_status"] == "published"


def test_corrupted_segment_text_blocks_time_only_edit_and_allows_repair(case):
    c = case
    with c.engine.begin() as db:
        db.execute(
            c.tables["videos"].update()
            .where(c.tables["videos"].c.video_id == c.video)
            .values(video_status="pending_review")
        )
        db.execute(
            c.tables["subtitle_segments"].update()
            .where(c.tables["subtitle_segments"].c.segment_id == c.segment)
            .values(text="\u3000\u00a0")
        )
    before = snapshot(c)
    time_only = c.client.patch(c.url, json={"expected_version": 2, "start_seconds": 10, "end_seconds": 20})
    assert time_only.status_code == 409
    assert time_only.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    assert snapshot(c) == before

    stale = c.client.patch(c.url, json={"expected_version": 99, "text": "修复字幕文本"})
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "CONTENT_CONFLICT"
    assert stale.json()["detail"]["current"]["text"] == "\u3000\u00a0"

    repaired = c.client.patch(c.url, json={"expected_version": 2, "text": "修复字幕文本"})
    assert repaired.status_code == 200
    assert repaired.json()["segment"]["text"] == "修复字幕文本"
    log, = read(c, "revision_logs")
    assert log["old_value"] == {"text": "\u3000\u00a0", "version": 2, "confirmation": "confirmed"}
    assert log["new_value"] == {"text": "修复字幕文本", "version": 3, "confirmation": "pending"}
    assert c.client.get(f"/api/courses/{c.course}/videos/{c.video}/review").status_code == 200


def test_high_precision_valid_segment_avoids_spurious_diff(case):
    c = case
    with c.engine.begin() as db:
        db.execute(
            c.tables["videos"].update()
            .where(c.tables["videos"].c.video_id == c.video)
            .values(video_status="pending_review")
        )
        db.execute(
            c.tables["subtitle_segments"].update()
            .where(c.tables["subtitle_segments"].c.segment_id == c.segment)
            .values(start_seconds=Decimal("118.0000000000000001"), end_seconds=Decimal("120"))
        )
    noop = c.client.patch(c.url, json={"expected_version": 2, "start_seconds": 118.0, "end_seconds": 120.0})
    assert noop.status_code == 422
    changed = c.client.patch(c.url, json={"expected_version": 2, "start_seconds": 118.0, "end_seconds": 121.0})
    assert changed.status_code == 200
    log, = read(c, "revision_logs")
    assert log["old_value"] == {"end_seconds": 120.0, "version": 2, "confirmation": "confirmed"}
    assert log["new_value"] == {"end_seconds": 121.0, "version": 3, "confirmation": "pending"}


class _DecimalAsText(sa.TypeDecorator):
    """测试专用列类型：在 SQLite 下原样保留任意精度 Decimal/非有限值以便校验守卫。"""

    impl = sa.Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else str(value)

    def process_result_value(self, value, dialect):
        return value


@pytest.mark.parametrize(
    ("bad_start", "bad_end", "conflict_serializable", "repair_start", "repair_end", "check_field", "expected_old"),
    [
        ("0", "1e-1000", False, 3500, 3600, "end_seconds", "1E-1000"),
        ("-1e-1000", "3600", False, 0, 3600, "start_seconds", "-1E-1000"),
        ("1e-1000", "3600", False, 0, 3600, "start_seconds", "1E-1000"),
        ("3500", "3600.00000000000000000001", True, 3500, 3600, "end_seconds", "3600.00000000000000000001"),
        ("10", "10", False, 3500, 3600, "end_seconds", 10.0),
        ("20", "10", False, 3500, 3600, "end_seconds", 10.0),
        ("-5", "10", False, 3500, 3600, "end_seconds", 10.0),
        ("0", "NaN", False, 3500, 3600, "end_seconds", "NaN"),
    ],
)
def test_unconstrained_corrupted_segment_ranges_rejected_and_repairable(
    monkeypatch, bad_start, bad_end, conflict_serializable, repair_start, repair_end, check_field, expected_old,
):
    """覆盖 SQLite 无法由 Numeric 约束表直接承载的下溢、高精度微越界、非正区间与非有限旧值。"""
    data = sa.MetaData()
    for table in (models.users, models.courses, models.course_members):
        table.to_metadata(data)
    sa.Table(
        "videos", data,
        sa.Column("video_id", sa.Uuid, primary_key=True), sa.Column("course_id", sa.Uuid),
        sa.Column("uploaded_by", sa.Uuid), sa.Column("title", sa.Text), sa.Column("original_filename", sa.Text),
        sa.Column("uploaded_at", sa.DateTime(timezone=True)), sa.Column("video_status", sa.Text),
        sa.Column("size_bytes", sa.BigInteger), sa.Column("media_type", sa.Text), sa.Column("storage_key", sa.Text),
        sa.Column("duration_seconds", _DecimalAsText), sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("content_version", sa.Integer),
    )
    sa.Table(
        "generation_tasks", data,
        sa.Column("task_id", sa.Uuid, primary_key=True), sa.Column("video_id", sa.Uuid),
        sa.Column("attempt_no", sa.Integer), sa.Column("progress", sa.Text),
    )
    sa.Table(
        "subtitle_segments", data,
        sa.Column("segment_id", sa.Uuid, primary_key=True), sa.Column("video_id", sa.Uuid),
        sa.Column("generation_task_id", sa.Uuid), sa.Column("sequence_no", sa.Integer),
        sa.Column("text", sa.Text), sa.Column("start_seconds", _DecimalAsText), sa.Column("end_seconds", _DecimalAsText),
        sa.Column("version", sa.Integer), sa.Column("confirmation", sa.Text),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
    )
    sa.Table(
        "chapters", data,
        sa.Column("chapter_id", sa.Uuid, primary_key=True), sa.Column("video_id", sa.Uuid),
        sa.Column("generation_task_id", sa.Uuid), sa.Column("confirmation", sa.Text),
    )
    sa.Table(
        "revision_logs", data,
        sa.Column("revision_id", sa.Uuid, primary_key=True), sa.Column("segment_id", sa.Uuid),
        sa.Column("operator_id", sa.Uuid), sa.Column("action", sa.Text),
        sa.Column("operated_at", sa.DateTime(timezone=True)),
        sa.Column("old_value", sa.JSON), sa.Column("new_value", sa.JSON),
    )
    eng = sa.create_engine("sqlite+pysqlite://")
    try:
        data.create_all(eng)
        monkeypatch.setattr(models, "metadata", data)
        now = datetime.now(UTC)
        course_id, video_id, batch_id, seg_id, actor_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
        with eng.begin() as db:
            db.execute(data.tables["videos"].insert().values(
                video_id=video_id, course_id=course_id, uploaded_by=actor_id, title="t",
                original_filename="t.mp4", uploaded_at=now, video_status="pending_review",
                size_bytes=1, media_type="video/mp4", storage_key="k",
                duration_seconds="3600", content_version=0,
            ))
            db.execute(data.tables["generation_tasks"].insert().values(
                task_id=batch_id, video_id=video_id, attempt_no=1, progress="succeeded",
            ))
            db.execute(data.tables["subtitle_segments"].insert().values(
                segment_id=seg_id, video_id=video_id, generation_task_id=batch_id, sequence_no=1,
                text="原文", start_seconds=bad_start, end_seconds=bad_end,
                version=1, confirmation="pending", updated_at=now,
            ))
            db.execute(data.tables["chapters"].insert().values(
                chapter_id=uuid4(), video_id=video_id, generation_task_id=batch_id, confirmation="pending",
            ))

        # 纯改文本被拒
        with pytest.raises(review.EditError) as text_exc:
            review.save_subtitle(
                eng, course_id, video_id, seg_id, actor_id,
                review.SubtitleEdit(expected_version=1, text="纯改文本"),
            )
        assert text_exc.value.status_code == 409 and text_exc.value.detail == {"code": "CONTENT_NOT_READY"}

        # 版本冲突口径
        with pytest.raises(review.EditError) as conflict_exc:
            review.save_subtitle(
                eng, course_id, video_id, seg_id, actor_id,
                review.SubtitleEdit(expected_version=99, start_seconds=repair_start, end_seconds=repair_end),
            )
        assert conflict_exc.value.status_code == 409
        if conflict_serializable:
            assert conflict_exc.value.detail["code"] == "CONTENT_CONFLICT"
            assert conflict_exc.value.detail["current"]["version"] == 1
        else:
            assert conflict_exc.value.detail == {"code": "CONTENT_NOT_READY"}

        # 合法新起止时间直接修复并留痕
        saved = review.save_subtitle(
            eng, course_id, video_id, seg_id, actor_id,
            review.SubtitleEdit(expected_version=1, start_seconds=repair_start, end_seconds=repair_end),
        )
        assert (saved.segment.start_seconds, saved.segment.end_seconds, saved.segment.version) == (
            float(repair_start), float(repair_end), 2,
        )
        with eng.connect() as db:
            log, = db.execute(sa.select(data.tables["revision_logs"])).mappings().all()
        assert log["old_value"][check_field] == expected_old
        expected_new = float(repair_start) if check_field == "start_seconds" else float(repair_end)
        assert log["new_value"][check_field] == expected_new
    finally:
        eng.dispose()
