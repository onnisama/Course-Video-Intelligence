"""#32 / V3-04、V3-05、V3-07：学生播放页的完整字幕、章节目录和章节定位。"""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from openapi_spec_validator.readers import read_from_filename
import pytest
import sqlalchemy as sa

from app import auth, auth_routes, courses, models, published_content
from app.main import create_app
from tests.support import add_course, add_video
from tests.test_course_routes import COOKIE, ORIGIN, sign_in
from tests.test_subtitle_review import prepare

VIDEO = "/api/courses/{course_id}/videos/{video_id}"
POSITION = VIDEO + "/chapters/{chapter_id}/position"
LISTS = ("subtitle-segments", "chapters")


def student_client(engine, monkeypatch):
    c = prepare(engine)
    with engine.begin() as db:
        db.execute(
            models.chapters.update().where(models.chapters.c.chapter_id == c.chapter)
            .values(confirmation="confirmed", start_seconds=300, end_seconds=Decimal("620.5"))
        )
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    c.base = VIDEO.format(course_id=c.course, video_id=c.video)
    c.position = POSITION.format(course_id=c.course, video_id=c.video, chapter_id=c.chapter)
    with TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        sign_in(client, engine, c.student)
        c.client = client
        yield c


@pytest.fixture(params=["engine", pytest.param("postgres_engine", marks=pytest.mark.postgres)])
def published(request, monkeypatch):
    yield from student_client(request.getfixturevalue(request.param), monkeypatch)


@pytest.fixture
def pg_student(postgres_engine, monkeypatch):
    yield from student_client(postgres_engine, monkeypatch)


def read_items(c, resource, video=None):
    video = video or c.video
    url = VIDEO.format(course_id=c.course, video_id=video)
    response = c.client.get(f"{url}/{resource}")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert set(data) == {"video_id", "items"}
    assert data["video_id"] == str(video)
    return data["items"]


def assert_position(c, expected, **kwargs):
    response = c.client.get(c.position, **kwargs)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"chapter_id": str(c.chapter), "start_seconds": expected}
    assert type(response.json()["start_seconds"]) in (int, float)


def assert_error(response, status, code):
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"code": code}}


def assert_video_error(c, status, code, *, base=None):
    for resource in (*LISTS, f"chapters/{c.chapter}/position"):
        assert_error(c.client.get(f"{base or c.base}/{resource}"), status, code)


def test_student_fields_have_stable_ids_and_no_review_or_task_details(published):
    c = published
    assert read_items(c, "subtitle-segments") == [{
        "segment_id": str(c.segment), "sequence_no": 1, "text": "偏微分方程",
        "start_seconds": 118, "end_seconds": 120, "ai_generated": True, "confirmation": "confirmed",
    }]
    assert read_items(c, "chapters") == [{
        "chapter_id": str(c.chapter), "sequence_no": 1, "title": "第一章", "summary": "偏微分方程基础",
        "start_seconds": 300, "end_seconds": 620.5, "ai_generated": True, "confirmation": "confirmed",
    }]


def test_complete_lists_filter_pending_and_sort_by_latest_time_then_sequence(published):
    c = published
    # 同一起点、重叠区间、毫秒起点，以及超过检索默认页大小的片段。
    extra = [
        dict(video_id=c.video, generation_task_id=c.batch, sequence_no=i,
             start_seconds=start, end_seconds=start + 2, updated_at=datetime.now(UTC),
             confirmation="pending" if i == 5 else "confirmed")
        for i, start in enumerate([Decimal("0.001"), 0, 0, 1, *range(10, 35)], start=2)
    ]
    with c.engine.begin() as db:
        db.execute(models.subtitle_segments.insert(), [
            {**row, "segment_id": uuid4(), "text": f"片段 {row['sequence_no']}"} for row in extra
        ])
        db.execute(models.chapters.insert(), [
            {**row, "chapter_id": uuid4(), "title": f"章节 {row['sequence_no']}", "summary": "合成摘要"}
            for row in extra
        ])
    for resource in LISTS:
        items = read_items(c, resource)
        assert [item["sequence_no"] for item in items] == [3, 4, 2, *range(6, 31), 1]
        assert [item["start_seconds"] for item in items[:3]] == [0, 0, 0.001]
        assert all(item["confirmation"] == "confirmed" and item["ai_generated"] for item in items)


def test_empty_and_pending_lists_are_distinct_from_missing_video(published):
    c = published
    empty = add_video(c.engine, c.course, c.teacher.id, status="published")
    for resource in LISTS:
        assert read_items(c, resource, empty) == []
    with c.engine.begin() as db:
        db.execute(models.chapters.update().where(models.chapters.c.video_id == c.video).values(confirmation="pending"))
    assert read_items(c, "chapters") == []
    assert_error(c.client.get(c.position), 404, "TARGET_NOT_FOUND")
    assert len(read_items(c, "subtitle-segments")) == 1
    with c.engine.begin() as db:
        db.execute(
            models.subtitle_segments.update().where(models.subtitle_segments.c.video_id == c.video)
            .values(confirmation="pending")
        )
    assert read_items(c, "subtitle-segments") == []


def test_republication_keeps_ids_origin_and_revised_content(published):
    c = published
    original_segment, = read_items(c, "subtitle-segments")
    original_chapter, = read_items(c, "chapters")
    assert_position(c, 300)
    with TestClient(c.client.app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as reviewer:
        sign_in(reviewer, c.engine, c.ta)
        segment = reviewer.patch(c.url, json={
            "expected_version": 2, "text": "修订后的字幕", "start_seconds": 121, "end_seconds": 123.5,
            "acknowledge_access_suspension": True,
        })
        assert segment.status_code == 200 and segment.json()["access_suspended"]
        assert_video_error(c, 404, "VIDEO_NOT_FOUND")
        assert_error(c.client.get(f"{c.base}/playback", headers={"Range": "bytes=0-99"}), 404, "VIDEO_NOT_FOUND")
        chapter = reviewer.patch(f"{c.base}/chapters/{c.chapter}", json={
            "expected_version": 1, "title": "差分法", "summary": "用相邻函数值近似导数。",
            "start_seconds": 301.5, "end_seconds": 622,
        })
        assert chapter.status_code == 200
        sign_in(reviewer, c.engine, c.teacher)
        for target in ("subtitle_segment", "chapter"):
            confirmation = reviewer.post(f"{c.base}/review/confirmations", json={
                "target_type": target, "confirm_all": True,
                "expected_content_version": chapter.json()["content_version"],
            })
            assert confirmation.status_code == 200 and confirmation.json()["confirmed_count"] == 1
        # 两类条目都已确认，但教师尚未重新发布。
        assert_video_error(c, 404, "VIDEO_NOT_FOUND")
        assert reviewer.post(f"{c.base}/publication").status_code == 200

    # 旧目录保留的 ID 仍可定位，过期的起点不能覆盖服务端修订值。
    assert_position(c, 301.5, params={"start_seconds": original_chapter["start_seconds"]})
    assert read_items(c, "subtitle-segments") == [
        {**original_segment, "text": "修订后的字幕", "start_seconds": 121, "end_seconds": 123.5},
    ]
    assert read_items(c, "chapters") == [
        {**original_chapter, "title": "差分法", "summary": "用相邻函数值近似导数。",
         "start_seconds": 301.5, "end_seconds": 622},
    ]


def test_unknown_duration_and_out_of_range_content(published):
    c = published
    video = models.videos.update().where(models.videos.c.video_id == c.video)
    with c.engine.begin() as db:
        db.execute(video.values(duration_seconds=None))
    assert read_items(c, "subtitle-segments")[0]["start_seconds"] == 118
    assert read_items(c, "chapters")[0]["start_seconds"] == 300
    assert_error(c.client.get(c.position), 409, "INVALID_POSITION")
    with c.engine.begin() as db:
        db.execute(video.values(duration_seconds=119))
    for resource in LISTS:
        assert_error(c.client.get(f"{c.base}/{resource}"), 503, "VIDEO_SERVICE_UNAVAILABLE")
    assert_error(c.client.get(c.position), 409, "INVALID_POSITION")


def test_position_uses_selected_chapter_without_search_and_checks_video_end(published):
    c = published
    # 同一视频的第二章。无需检索或预加载目录即可按目标 ID 定位。
    second = uuid4()
    with c.engine.begin() as db:
        db.execute(models.chapters.insert().values(
            chapter_id=second, video_id=c.video, generation_task_id=c.batch, sequence_no=2,
            title="第二章", summary="第二章摘要", confirmation="confirmed", updated_at=datetime.now(UTC),
            start_seconds=Decimal("630.375"), end_seconds=900,
        ))
    response = c.client.get(f"{c.base}/chapters/{second}/position")
    assert response.status_code == 200
    assert response.json() == {"chapter_id": str(second), "start_seconds": 630.375}
    for start in ("0", "0.001", "300.25"):
        with c.engine.begin() as db:
            db.execute(models.chapters.update().where(models.chapters.c.chapter_id == c.chapter)
                       .values(start_seconds=Decimal(start)))
        assert_position(c, float(start))
    for duration in (Decimal("300.25"), 0):
        with c.engine.begin() as db:
            db.execute(models.videos.update().where(models.videos.c.video_id == c.video)
                       .values(duration_seconds=duration))
        assert_error(c.client.get(c.position), 409, "INVALID_POSITION")


@pytest.mark.parametrize("start", [None, "invalid", Decimal("-0.001"), Decimal("NaN"), Decimal("Infinity")])
def test_invalid_chapter_start_never_defaults_to_zero(start):
    with pytest.raises(published_content.PublishedContentError) as error:
        published_content._position_seconds(start, Decimal(3600))
    assert (error.value.status_code, error.value.code) == (409, "INVALID_POSITION")


@pytest.mark.postgres
def test_position_rejects_zero_underflow_rounding_to_video_end_and_overflow(pg_student):
    c = pg_student
    for start, duration in (("1e-1000", "300"), ("299.99999999999999999", "300"), ("100", "1e1000")):
        with c.engine.begin() as db:
            db.execute(
                models.chapters.update().where(models.chapters.c.chapter_id == c.chapter)
                .values(start_seconds=Decimal(start))
            )
            db.execute(
                models.videos.update().where(models.videos.c.video_id == c.video)
                .values(duration_seconds=Decimal(duration))
            )
        assert_error(c.client.get(c.position), 409, "INVALID_POSITION")


def test_permissions_session_and_revocation_are_checked_each_time(published):
    c = published
    for resource in LISTS:
        assert read_items(c, resource)
    assert_position(c, 300)
    courses.revoke_course_role(c.engine, c.course, c.student.id)
    assert_video_error(c, 403, "FORBIDDEN")
    assert_error(c.client.get(f"{c.base}/playback", headers={"Range": "bytes=0-99"}), 403, "FORBIDDEN")
    auth.revoke_session(c.engine, c.client.cookies[COOKIE])
    assert_video_error(c, 401, "AUTH_REQUIRED")
    c.client.cookies.clear()
    assert_video_error(c, 401, "AUTH_REQUIRED")
    for actor in (c.teacher, c.ta):
        sign_in(c.client, c.engine, actor)
        assert_video_error(c, 403, "FORBIDDEN")


def test_video_must_be_published_in_authorized_course(published):
    c = published
    other = add_course(c.engine, c.teacher)
    foreign = add_video(c.engine, other, c.teacher.id, status="published")
    assert_video_error(c, 403, "FORBIDDEN", base=VIDEO.format(course_id=other, video_id=foreign))
    for video in (foreign, uuid4()):
        assert_video_error(c, 404, "VIDEO_NOT_FOUND", base=VIDEO.format(course_id=c.course, video_id=video))
    # 目标缺失或属于另一视频，不能因视频时长未知而泄漏目标信息。
    sibling = add_video(c.engine, c.course, c.teacher.id, status="published")
    assert_error(c.client.get(c.position.replace(str(c.video), str(sibling))), 404, "TARGET_NOT_FOUND")
    assert_error(c.client.get(f"{c.base}/chapters/{uuid4()}/position"), 404, "TARGET_NOT_FOUND")
    for status in ("draft", "pending_review"):
        with c.engine.begin() as db:
            db.execute(models.videos.update().where(models.videos.c.video_id == c.video).values(video_status=status))
        assert_video_error(c, 404, "VIDEO_NOT_FOUND")


def test_invalid_ids_and_database_failure_do_not_return_empty_lists(published):
    c = published
    for value in (c.course, c.video):
        assert_video_error(c, 422, "INVALID_REQUEST", base=c.base.replace(str(value), "invalid"))
    assert_error(c.client.get(f"{c.base}/chapters/invalid/position"), 422, "INVALID_REQUEST")

    def fail_content_read(conn, cursor, statement, parameters, context, executemany):
        if "subtitle_segments" in statement or "chapters" in statement:
            raise sa.exc.SQLAlchemyError("internal database details")

    sa.event.listen(c.engine, "before_cursor_execute", fail_content_read)
    try:
        assert_video_error(c, 503, "VIDEO_SERVICE_UNAVAILABLE")
    finally:
        sa.event.remove(c.engine, "before_cursor_execute", fail_content_read)


@pytest.mark.postgres
@pytest.mark.parametrize("resource", (*LISTS, "position"))
def test_read_cannot_mix_published_status_with_unreleased_revision(pg_student, resource):
    c = pg_student
    url = c.position if resource == "position" else f"{c.base}/{resource}"
    original = c.client.get(url)
    assert original.status_code == 200
    changed = False

    def revise_after_video_read(conn, cursor, statement, parameters, context, executemany):
        nonlocal changed
        if changed or not statement.lstrip().startswith("SELECT") or "FROM videos" not in statement:
            return
        # 在另一连接提交已确认但尚未重新发布的版本，模拟查完发布状态后发生修订。
        changed = True
        with c.engine.begin() as db:
            db.execute(models.videos.update().where(models.videos.c.video_id == c.video)
                       .values(video_status="pending_review"))
            db.execute(models.subtitle_segments.update().where(models.subtitle_segments.c.segment_id == c.segment)
                       .values(text="尚未发布"))
            db.execute(models.chapters.update().where(models.chapters.c.chapter_id == c.chapter)
                       .values(summary="尚未发布", start_seconds=310))

    sa.event.listen(c.engine, "after_cursor_execute", revise_after_video_read)
    try:
        response = c.client.get(url)
        assert response.status_code == 200 and response.json() == original.json()
        assert changed
    finally:
        sa.event.remove(c.engine, "after_cursor_execute", revise_after_video_read)
    assert_video_error(c, 404, "VIDEO_NOT_FOUND")


@pytest.mark.postgres
@pytest.mark.parametrize("start,end", [("1e-1000", "1"), ("1", "1.0000000000000000001"), ("0", "1e1000")])
def test_unrepresentable_interval_is_not_returned_as_playable(pg_student, start, end):
    c = pg_student
    with c.engine.begin() as db:
        db.execute(models.videos.update().where(models.videos.c.video_id == c.video).values(duration_seconds=None))
        for table in (models.subtitle_segments, models.chapters):
            db.execute(table.update().where(table.c.video_id == c.video)
                       .values(start_seconds=Decimal(start), end_seconds=Decimal(end)))
    for resource in LISTS:
        assert_error(c.client.get(f"{c.base}/{resource}"), 503, "VIDEO_SERVICE_UNAVAILABLE")


def test_position_openapi_matches_runtime():
    path = Path(__file__).resolve().parents[2] / "docs/design/openapi.yaml"
    for spec in (read_from_filename(str(path))[0], create_app().openapi()):
        operation = spec["paths"][POSITION]["get"]
        assert operation["operationId"] == "getPublishedChapterPosition"
        assert operation["security"] == [{"SessionCookie": []}]
        assert "requestBody" not in operation
        params = [
            spec["components"]["parameters"][p["$ref"].split("/")[-1]] if "$ref" in p else p
            for p in operation["parameters"]
        ]
        assert {p["name"] for p in params} == {"course_id", "video_id", "chapter_id"}
        assert all(p["in"] == "path" and p["required"] and p["schema"]["format"] == "uuid" for p in params)
        responses = operation["responses"]
        assert set(responses) == {"200", "401", "403", "404", "409", "422", "503"}
        for response in responses.values():
            if "$ref" in response:
                response = spec["components"]["responses"][response["$ref"].split("/")[-1]]
            assert "Cache-Control" in response["headers"]
        schema = responses["200"]["content"]["application/json"]["schema"]
        assert schema["$ref"] == "#/components/schemas/PublishedChapterPosition"
        model = spec["components"]["schemas"]["PublishedChapterPosition"]
        assert model["additionalProperties"] is False
        assert set(model["required"]) == set(model["properties"]) == {"chapter_id", "start_seconds"}
        assert model["properties"]["chapter_id"]["format"] == "uuid"
        assert model["properties"]["start_seconds"]["type"] == "number"
        assert model["properties"]["start_seconds"]["minimum"] == 0


def test_contracted_and_runtime_openapi_match():
    path = Path(__file__).resolve().parents[2] / "docs/design/openapi.yaml"
    shared = {"sequence_no", "start_seconds", "end_seconds", "ai_generated", "confirmation"}
    for spec in (read_from_filename(str(path))[0], create_app().openapi()):
        schemas = spec["components"]["schemas"]
        for resource, operation, model, fields in (
            ("subtitle-segments", "listPublishedSubtitleSegments", "PublishedSubtitleList", {"segment_id", "text"}),
            ("chapters", "listPublishedChapters", "PublishedChapterList", {"chapter_id", "title", "summary"}),
        ):
            get = spec["paths"][f"{VIDEO}/{resource}"]["get"]
            assert get["operationId"] == operation
            assert get["security"] == [{"SessionCookie": []}]
            assert "requestBody" not in get
            responses = get["responses"]
            assert set(responses) == {"200", "401", "403", "404", "422", "503"}
            ok = responses["200"]
            assert "Cache-Control" in ok["headers"]
            assert ok["content"]["application/json"]["schema"]["$ref"] == f"#/components/schemas/{model}"
            page = schemas[model]
            assert set(page["required"]) == set(page["properties"]) == {"video_id", "items"}
            item = schemas[page["properties"]["items"]["items"]["$ref"].split("/")[-1]]
            assert set(item["required"]) == set(item["properties"]) == shared | fields
            assert item["properties"]["confirmation"]["const"] == "confirmed"
            assert item["properties"]["ai_generated"]["type"] == "boolean"
            for seconds in ("start_seconds", "end_seconds"):
                assert item["properties"][seconds]["type"] == "number"
