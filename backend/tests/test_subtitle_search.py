"""学生课内字幕检索与上下文接口回归（#28、#30、#33）。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from secrets import token_urlsafe
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from app import auth, auth_routes, course_member_routes, courses, models, permissions, subtitle_search
from app.main import create_app
from tests.support import add_course, add_video

_ORIGIN = "http://127.0.0.1:5173"
_COOKIE = "fixture_subtitle_search_session"
_KEYWORD = "偏微分方程"


@dataclass(frozen=True)
class SearchFixture:
    client: TestClient
    engine: object
    teacher: auth.UserIdentity
    student: auth.UserIdentity
    assistant: auth.UserIdentity
    outsider: auth.UserIdentity
    course_id: UUID
    other_course_id: UUID
    password: str
    video_first: UUID
    video_second: UUID
    video_single: UUID
    video_reordered: UUID
    video_tied: UUID
    video_draft: UUID
    video_pending: UUID
    video_other: UUID
    first_segments: tuple[UUID, ...]
    second_segments: tuple[UUID, ...]
    single_segment: UUID
    reordered_segments: tuple[UUID, ...]
    tied_segments: tuple[UUID, ...]
    other_segment: UUID
    pending_segment: UUID


def _make_video(engine, course_id, teacher, *, video_id, title, status="published"):
    add_video(engine, course_id, teacher.id, video_id=video_id, status=status)
    with engine.begin() as connection:
        connection.execute(
            models.videos.update()
            .where(models.videos.c.video_id == video_id)
            .values(title=title, duration_seconds=Decimal("3600"))
        )
    return video_id


def _add_segments(engine, video_id, teacher_id, specs):
    now = datetime(2026, 12, 24, 5, 0, tzinfo=UTC)
    auth_id = uuid4()
    task_id = uuid4()
    segment_ids = []
    with engine.begin() as connection:
        connection.execute(
            models.external_processing_authorizations.insert().values(
                authorization_id=auth_id,
                video_id=video_id,
                confirmed_by=teacher_id,
                confirmed_at=now,
                services=["asr", "llm"],
                data_categories=["audio", "subtitle_text"],
                purpose="subtitle_and_chapter_generation",
            )
        )
        connection.execute(
            models.generation_tasks.insert().values(
                task_id=task_id,
                video_id=video_id,
                attempt_no=1,
                progress="succeeded",
                failure_reason=None,
                authorization_id=auth_id,
                started_at=now,
                finished_at=now + timedelta(minutes=1),
            )
        )
        for index, spec in enumerate(specs, start=1):
            segment_id = spec.get("segment_id", uuid4())
            segment_ids.append(segment_id)
            connection.execute(
                models.subtitle_segments.insert().values(
                    segment_id=segment_id,
                    video_id=video_id,
                    generation_task_id=task_id,
                    sequence_no=spec.get("sequence_no", index),
                    text=spec["text"],
                    start_seconds=Decimal(str(spec["start"])),
                    end_seconds=Decimal(str(spec["end"])),
                    confirmation=spec.get("confirmation", "confirmed"),
                    version=1,
                    updated_at=now,
                )
            )
    return tuple(segment_ids)


@pytest.fixture
def search_env(engine, monkeypatch):
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    monkeypatch.setattr(course_member_routes, "get_engine", lambda: engine)
    monkeypatch.setenv("AUTH_COOKIE_NAME", _COOKIE)
    password = token_urlsafe(24)
    teacher = auth.create_account(engine, "search-teacher", password)
    student = auth.create_account(engine, "search-student", password)
    assistant = auth.create_account(engine, "search-assistant", password)
    outsider = auth.create_account(engine, "search-outsider", password)
    permissions.grant_course_creation_permission(engine, teacher.id)
    course_id = add_course(engine, teacher)
    other_course_id = add_course(engine, teacher)
    courses.grant_course_role(engine, course_id, student.id, courses.CourseRole.STUDENT, teacher.id)
    courses.grant_course_role(engine, course_id, assistant.id, courses.CourseRole.TA, teacher.id)

    video_first = _make_video(
        engine, course_id, teacher, video_id=UUID(int=1), title="第 3 讲 偏微分方程",
    )
    first_segments = _add_segments(engine, video_first, teacher.id, [
        {"text": "下面讨论偏微分方程的数值解。", "start": 118, "end": 120},
        {"text": "偏微分方程在物理中的应用。", "start": 120, "end": 125},
        {"text": "最后总结。", "start": 125, "end": 130},
        {"text": "偏微分方程待审核内容。", "start": 130, "end": 135, "confirmation": "pending"},
    ])
    video_second = _make_video(
        engine, course_id, teacher, video_id=UUID(int=2), title="第 4 讲 边界条件",
    )
    second_segments = _add_segments(engine, video_second, teacher.id, [
        {"text": "偏微分方程的边界条件。", "start": 10, "end": 15},
        {"text": "DeepSeek 校正与 100% 进度，字段 a_b，路径 C:\\temp。", "start": 15, "end": 20},
        {"text": "偏微分方程的另一处命中。", "start": 20, "end": 25},
    ])
    video_single = _make_video(
        engine, course_id, teacher, video_id=UUID(int=6), title="单条字幕",
    )
    single_segment = _add_segments(engine, video_single, teacher.id, [
        {"text": "偏微分方程单条字幕。", "start": 0, "end": 2},
    ])[0]
    video_reordered = _make_video(
        engine, course_id, teacher, video_id=UUID(int=7), title="时间重排",
    )
    reordered_segments = _add_segments(engine, video_reordered, teacher.id, [
        {"text": "第三十秒开始。", "start": 30, "end": 35, "sequence_no": 1},
        {"text": "第十秒开始。", "start": 10, "end": 15, "sequence_no": 2},
        {"text": "第二十秒开始。", "start": 20, "end": 25, "sequence_no": 3},
    ])
    video_tied = _make_video(
        engine, course_id, teacher, video_id=UUID(int=8), title="同起点",
    )
    tied_segments = _add_segments(engine, video_tied, teacher.id, [
        {"text": "同起点一。", "start": 5, "end": 6, "sequence_no": 1},
        {"text": "同起点二。", "start": 5, "end": 7, "sequence_no": 2},
    ])
    video_draft = _make_video(
        engine, course_id, teacher, video_id=UUID(int=3), title="草稿", status="draft",
    )
    _add_segments(engine, video_draft, teacher.id, [
        {"text": "偏微分方程草稿。", "start": 0, "end": 5},
    ])
    video_pending = _make_video(
        engine, course_id, teacher, video_id=UUID(int=4), title="待审核", status="pending_review",
    )
    pending_segment = _add_segments(engine, video_pending, teacher.id, [
        {"text": "偏微分方程待审核。", "start": 0, "end": 5},
    ])[0]
    video_other = _make_video(
        engine, other_course_id, teacher, video_id=UUID(int=5), title="其他课程",
    )
    other_segment = _add_segments(engine, video_other, teacher.id, [
        {"text": "偏微分方程其他课程。", "start": 0, "end": 5},
    ])[0]

    with TestClient(create_app(), base_url=_ORIGIN) as client:
        yield SearchFixture(
            client=client,
            engine=engine,
            teacher=teacher,
            student=student,
            assistant=assistant,
            outsider=outsider,
            course_id=course_id,
            other_course_id=other_course_id,
            password=password,
            video_first=video_first,
            video_second=video_second,
            video_single=video_single,
            video_reordered=video_reordered,
            video_tied=video_tied,
            video_draft=video_draft,
            video_pending=video_pending,
            video_other=video_other,
            first_segments=first_segments,
            second_segments=second_segments,
            single_segment=single_segment,
            reordered_segments=reordered_segments,
            tied_segments=tied_segments,
            other_segment=other_segment,
            pending_segment=pending_segment,
        )


def _sign_in(client, identity, password):
    response = client.post(
        "/api/auth/login",
        headers={"Origin": _ORIGIN},
        json={"username": identity.username, "password": password},
    )
    assert response.status_code == 200


def _search_url(course_id):
    return f"/api/courses/{course_id}/subtitle-search"


def _context_url(course_id, video_id, segment_id):
    return (
        f"/api/courses/{course_id}/videos/{video_id}"
        f"/subtitle-segments/{segment_id}/context"
    )


def _assert_error(response, status, code):
    assert response.status_code == status
    assert response.json() == {"detail": {"code": code}}
    assert response.headers["cache-control"] == "no-store"


def test_search_filters_published_confirmed_content_and_sorts(search_env):
    fixture = search_env
    _sign_in(fixture.client, fixture.student, fixture.password)

    response = fixture.client.get(_search_url(fixture.course_id), params={"keyword": _KEYWORD})

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["page"] == 1
    assert body["page_size"] == 20
    assert body["total"] == 5
    assert [item["segment_id"] for item in body["items"]] == [
        str(fixture.first_segments[0]),
        str(fixture.first_segments[1]),
        str(fixture.second_segments[0]),
        str(fixture.second_segments[2]),
        str(fixture.single_segment),
    ]
    assert body["items"][0] == {
        "video_id": str(fixture.video_first),
        "video_title": "第 3 讲 偏微分方程",
        "segment_id": str(fixture.first_segments[0]),
        "text": "下面讨论偏微分方程的数值解。",
        "start_seconds": 118.0,
    }
    assert [item["start_seconds"] for item in body["items"]] == [118.0, 120.0, 10.0, 20.0, 0.0]


def test_search_trims_keyword_before_matching(search_env):
    fixture = search_env
    _sign_in(fixture.client, fixture.student, fixture.password)

    response = fixture.client.get(
        _search_url(fixture.course_id), params={"keyword": "  偏微分方程  "},
    )

    assert response.status_code == 200
    assert response.json()["total"] == 5


def test_search_paginates_over_distinct_visible_hits(search_env):
    fixture = search_env
    _sign_in(fixture.client, fixture.student, fixture.password)
    expected = [
        [str(fixture.first_segments[0]), str(fixture.first_segments[1])],
        [str(fixture.second_segments[0]), str(fixture.second_segments[2])],
        [str(fixture.single_segment)],
        [],
    ]
    for page, expected_ids in enumerate(expected, start=1):
        response = fixture.client.get(
            _search_url(fixture.course_id),
            params={"keyword": _KEYWORD, "page": page, "page_size": 2},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 5
        assert body["page"] == page
        assert body["page_size"] == 2
        assert [item["segment_id"] for item in body["items"]] == expected_ids
        assert len(body["items"]) == min(2, max(0, 5 - (page - 1) * 2))


@pytest.mark.parametrize(
    ("keyword", "expected_total"),
    [
        ("%", 1),
        ("_", 1),
        ("\\", 1),
        ("deepseek", 1),
        ("DEEPSEEK", 1),
        ("不存在", 0),
    ],
)
def test_search_matches_keyword_as_case_insensitive_literal(search_env, keyword, expected_total):
    fixture = search_env
    _sign_in(fixture.client, fixture.student, fixture.password)

    response = fixture.client.get(_search_url(fixture.course_id), params={"keyword": keyword})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == expected_total
    if expected_total == 1:
        assert body["items"][0]["segment_id"] == str(fixture.second_segments[1])
        assert body["items"][0]["video_id"] == str(fixture.video_second)


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"keyword": ""},
        {"keyword": "   "},
        {"keyword": "\u3000\u00a0\t"},
        {"keyword": "\x00"},
        {"keyword": _KEYWORD, "page": 0},
        {"keyword": _KEYWORD, "page": -1},
        {"keyword": _KEYWORD, "page": "abc"},
        {"keyword": _KEYWORD, "page_size": 0},
        {"keyword": _KEYWORD, "page_size": -1},
        {"keyword": _KEYWORD, "page_size": "abc"},
    ],
)
def test_search_rejects_invalid_keyword_and_pagination(search_env, params):
    fixture = search_env
    _sign_in(fixture.client, fixture.student, fixture.password)

    response = fixture.client.get(_search_url(fixture.course_id), params=params)

    _assert_error(response, 422, "INVALID_REQUEST")


def test_search_handles_very_large_page_and_page_size_without_overflow(search_env):
    fixture = search_env
    _sign_in(fixture.client, fixture.student, fixture.password)

    empty_page = fixture.client.get(
        _search_url(fixture.course_id),
        params={"keyword": _KEYWORD, "page": 10**20},
    )
    assert empty_page.status_code == 200
    assert empty_page.json()["items"] == []
    assert empty_page.json()["total"] == 5

    huge_page_size = fixture.client.get(
        _search_url(fixture.course_id),
        params={"keyword": _KEYWORD, "page_size": 10**20},
    )
    assert huge_page_size.status_code == 200
    assert huge_page_size.json()["total"] == 5
    assert len(huge_page_size.json()["items"]) == 5


def test_search_requires_student_course_permission(search_env):
    fixture = search_env
    url = _search_url(fixture.course_id)

    _assert_error(fixture.client.get(url, params={"keyword": _KEYWORD}), 401, "AUTH_REQUIRED")

    for actor in (fixture.teacher, fixture.assistant, fixture.outsider):
        _sign_in(fixture.client, actor, fixture.password)
        _assert_error(fixture.client.get(url, params={"keyword": _KEYWORD}), 403, "FORBIDDEN")

    _sign_in(fixture.client, fixture.student, fixture.password)
    _assert_error(
        fixture.client.get(_search_url(fixture.other_course_id), params={"keyword": _KEYWORD}),
        403, "FORBIDDEN",
    )


def test_context_returns_adjacent_visible_segments_in_time_order(search_env):
    fixture = search_env
    _sign_in(fixture.client, fixture.student, fixture.password)

    def context(video_id, segment_id):
        response = fixture.client.get(_context_url(fixture.course_id, video_id, segment_id))
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    middle = context(fixture.video_first, fixture.first_segments[1])
    assert middle["video_id"] == str(fixture.video_first)
    assert middle["hit_segment_id"] == str(fixture.first_segments[1])
    assert [item["segment_id"] for item in middle["items"]] == [
        str(fixture.first_segments[0]),
        str(fixture.first_segments[1]),
        str(fixture.first_segments[2]),
    ]
    assert middle["items"][1] == {
        "segment_id": str(fixture.first_segments[1]),
        "text": "偏微分方程在物理中的应用。",
        "start_seconds": 120.0,
        "end_seconds": 125.0,
    }

    first = context(fixture.video_first, fixture.first_segments[0])
    assert [item["segment_id"] for item in first["items"]] == [
        str(fixture.first_segments[0]),
        str(fixture.first_segments[1]),
    ]

    last = context(fixture.video_first, fixture.first_segments[2])
    assert [item["segment_id"] for item in last["items"]] == [
        str(fixture.first_segments[1]),
        str(fixture.first_segments[2]),
    ]

    single = context(fixture.video_single, fixture.single_segment)
    assert [item["segment_id"] for item in single["items"]] == [str(fixture.single_segment)]

    reordered_second = context(fixture.video_reordered, fixture.reordered_segments[1])
    assert [item["segment_id"] for item in reordered_second["items"]] == [
        str(fixture.reordered_segments[1]),
        str(fixture.reordered_segments[2]),
    ]
    reordered_first = context(fixture.video_reordered, fixture.reordered_segments[0])
    assert [item["segment_id"] for item in reordered_first["items"]] == [
        str(fixture.reordered_segments[2]),
        str(fixture.reordered_segments[0]),
    ]

    tied_first = context(fixture.video_tied, fixture.tied_segments[0])
    assert [item["segment_id"] for item in tied_first["items"]] == [
        str(fixture.tied_segments[0]),
        str(fixture.tied_segments[1]),
    ]
    tied_second = context(fixture.video_tied, fixture.tied_segments[1])
    assert [item["segment_id"] for item in tied_second["items"]] == [
        str(fixture.tied_segments[0]),
        str(fixture.tied_segments[1]),
    ]


def test_context_requires_student_course_permission_and_hides_unavailable_content(search_env):
    fixture = search_env
    url = _context_url(fixture.course_id, fixture.video_first, fixture.first_segments[0])

    _assert_error(fixture.client.get(url), 401, "AUTH_REQUIRED")

    for actor in (fixture.teacher, fixture.assistant, fixture.outsider):
        _sign_in(fixture.client, actor, fixture.password)
        _assert_error(fixture.client.get(url), 403, "FORBIDDEN")

    _sign_in(fixture.client, fixture.student, fixture.password)
    _assert_error(
        fixture.client.get(_context_url(fixture.other_course_id, fixture.video_other, fixture.other_segment)),
        403, "FORBIDDEN",
    )
    _assert_error(
        fixture.client.get(_context_url(fixture.course_id, fixture.video_other, fixture.other_segment)),
        404, "VIDEO_NOT_FOUND",
    )
    _assert_error(
        fixture.client.get(_context_url(fixture.course_id, fixture.video_draft, fixture.first_segments[0])),
        404, "VIDEO_NOT_FOUND",
    )
    _assert_error(
        fixture.client.get(_context_url(fixture.course_id, fixture.video_pending, fixture.pending_segment)),
        404, "VIDEO_NOT_FOUND",
    )
    _assert_error(
        fixture.client.get(_context_url(fixture.course_id, fixture.video_first, uuid4())),
        404, "TARGET_NOT_FOUND",
    )
    _assert_error(
        fixture.client.get(_context_url(fixture.course_id, fixture.video_first, fixture.second_segments[0])),
        404, "TARGET_NOT_FOUND",
    )
    _assert_error(
        fixture.client.get(_context_url(fixture.course_id, fixture.video_first, fixture.first_segments[3])),
        404, "TARGET_NOT_FOUND",
    )
    _assert_error(
        fixture.client.get(_context_url(fixture.course_id, "invalid", fixture.first_segments[0])),
        422, "INVALID_REQUEST",
    )


def test_revoke_and_unpublish_take_effect_on_next_request(search_env):
    fixture = search_env
    _sign_in(fixture.client, fixture.student, fixture.password)
    search_url = _search_url(fixture.course_id)
    context_url = _context_url(fixture.course_id, fixture.video_first, fixture.first_segments[0])

    assert fixture.client.get(search_url, params={"keyword": _KEYWORD}).json()["total"] == 5
    assert fixture.client.get(context_url).status_code == 200

    with fixture.engine.begin() as connection:
        connection.execute(
            models.videos.update()
            .where(models.videos.c.video_id == fixture.video_first)
            .values(video_status="pending_review")
        )
    hidden = fixture.client.get(search_url, params={"keyword": _KEYWORD})
    assert hidden.status_code == 200
    assert hidden.json()["total"] == 3
    assert all(item["video_id"] != str(fixture.video_first) for item in hidden.json()["items"])
    _assert_error(fixture.client.get(context_url), 404, "VIDEO_NOT_FOUND")

    with fixture.engine.begin() as connection:
        connection.execute(
            models.videos.update()
            .where(models.videos.c.video_id == fixture.video_first)
            .values(video_status="published")
        )
    assert fixture.client.get(search_url, params={"keyword": _KEYWORD}).json()["total"] == 5
    assert fixture.client.get(context_url).status_code == 200

    courses.revoke_course_role(fixture.engine, fixture.course_id, fixture.student.id)
    _assert_error(fixture.client.get(search_url, params={"keyword": _KEYWORD}), 403, "FORBIDDEN")
    _assert_error(fixture.client.get(context_url), 403, "FORBIDDEN")


def test_service_rejects_lone_surrogate_and_invalid_pagination(search_env):
    fixture = search_env
    with pytest.raises(subtitle_search.SearchError) as surrogate:
        subtitle_search.search_subtitles(fixture.engine, fixture.course_id, "\ud800")
    assert surrogate.value.status_code == 422
    with pytest.raises(subtitle_search.SearchError) as pagination:
        subtitle_search.search_subtitles(fixture.engine, fixture.course_id, _KEYWORD, page=0)
    assert pagination.value.status_code == 422


def test_service_maps_database_failure_to_route_specific_unavailable(search_env):
    fixture = search_env

    class BrokenEngine:
        def connect(self):
            raise OperationalError("select 1", {}, Exception("database unavailable"))

    with pytest.raises(subtitle_search.SearchError) as search_failure:
        subtitle_search.search_subtitles(BrokenEngine(), fixture.course_id, _KEYWORD)
    assert (search_failure.value.status_code, search_failure.value.code) == (503, "COURSE_UNAVAILABLE")

    with pytest.raises(subtitle_search.SearchError) as context_failure:
        subtitle_search.get_subtitle_context(
            BrokenEngine(), fixture.course_id, fixture.video_first, fixture.first_segments[0],
        )
    assert (context_failure.value.status_code, context_failure.value.code) == (503, "VIDEO_SERVICE_UNAVAILABLE")


def test_permission_query_database_failure_uses_route_specific_unavailable(search_env, monkeypatch):
    fixture = search_env
    _sign_in(fixture.client, fixture.student, fixture.password)

    def fail_permission(*args, **kwargs):
        raise OperationalError("select 1", {}, Exception("database unavailable"))

    monkeypatch.setattr(permissions, "require_session_course_permission", fail_permission)

    _assert_error(
        fixture.client.get(_search_url(fixture.course_id), params={"keyword": _KEYWORD}),
        503, "COURSE_UNAVAILABLE",
    )
    _assert_error(
        fixture.client.get(_context_url(fixture.course_id, fixture.video_first, fixture.first_segments[0])),
        503, "VIDEO_SERVICE_UNAVAILABLE",
    )


def test_runtime_openapi_documents_search_and_context_routes(search_env):
    schema = search_env.client.get("/openapi.json").json()
    search = schema["paths"]["/api/courses/{course_id}/subtitle-search"]["get"]
    context = schema["paths"][
        "/api/courses/{course_id}/videos/{video_id}/subtitle-segments/{segment_id}/context"
    ]["get"]

    assert search["operationId"] == "searchCourseSubtitles"
    assert context["operationId"] == "readSubtitleContext"
    assert search["security"] == context["security"] == [{"SessionCookie": []}]
    assert set(search["responses"]) == {"200", "401", "403", "422", "503"}
    assert set(context["responses"]) == {"200", "401", "403", "404", "422", "503"}


def test_search_and_context_reuse_single_connection_per_request(search_env):
    fixture = search_env
    checkouts = 0
    executed_sql: list[str] = []

    def on_checkout(_dbapi_conn, _conn_record, _conn_proxy):
        nonlocal checkouts
        checkouts += 1

    def on_execute(_conn, _cursor, statement, _parameters, _context, _executemany):
        normalized = statement.strip().upper()
        if normalized and normalized != "SELECT 1":
            executed_sql.append(statement)

    event.listen(fixture.engine, "checkout", on_checkout)
    event.listen(fixture.engine, "before_cursor_execute", on_execute)
    try:
        search_url = _search_url(fixture.course_id)
        context_url = _context_url(fixture.course_id, fixture.video_first, fixture.first_segments[0])

        checkouts = 0
        executed_sql.clear()
        _assert_error(fixture.client.get(search_url, params={"keyword": _KEYWORD}), 401, "AUTH_REQUIRED")
        assert checkouts == 0
        assert len(executed_sql) == 0

        _sign_in(fixture.client, fixture.student, fixture.password)

        checkouts = 0
        executed_sql.clear()
        assert fixture.client.get(search_url, params={"keyword": _KEYWORD}).status_code == 200
        assert checkouts == 1
        assert len(executed_sql) == 2

        checkouts = 0
        executed_sql.clear()
        assert fixture.client.get(context_url).status_code == 200
        assert checkouts == 1
        assert len(executed_sql) == 2

        checkouts = 0
        executed_sql.clear()
        _assert_error(
            fixture.client.get(_search_url(fixture.other_course_id), params={"keyword": _KEYWORD}),
            403, "FORBIDDEN",
        )
        assert checkouts == 1
        assert len(executed_sql) == 1
    finally:
        event.remove(fixture.engine, "checkout", on_checkout)
        event.remove(fixture.engine, "before_cursor_execute", on_execute)


def test_require_session_course_permission_boundaries(search_env):
    fixture = search_env
    # 未知 action 应立即拒绝
    with pytest.raises(ValueError, match="未知的课程操作"):
        permissions.require_session_course_permission(
            fixture.engine, "non-existent", fixture.course_id, "course:unknown",
        )

    # 无效 token 返回 None
    assert (
        permissions.require_session_course_permission(
            fixture.engine, "invalid-token", fixture.course_id, permissions.CourseAction.VIDEO_PLAY_PUBLISHED,
        )
        is None
    )

    _, student_token = auth.start_session(fixture.engine, fixture.student.username, fixture.password)
    identity, role = permissions.require_session_course_permission(
        fixture.engine, student_token, fixture.course_id, permissions.CourseAction.VIDEO_PLAY_PUBLISHED,
    )
    assert identity == fixture.student
    assert role is courses.CourseRole.STUDENT

    # 非成员 / 跨课程 / 教师 / 助教均抛 PermissionDenied
    with pytest.raises(courses.PermissionDenied):
        permissions.require_session_course_permission(
            fixture.engine, student_token, fixture.other_course_id, permissions.CourseAction.VIDEO_PLAY_PUBLISHED,
        )
    for actor in (fixture.teacher, fixture.assistant, fixture.outsider):
        _, token = auth.start_session(fixture.engine, actor.username, fixture.password)
        with pytest.raises(courses.PermissionDenied):
            permissions.require_session_course_permission(
                fixture.engine, token, fixture.course_id, permissions.CourseAction.VIDEO_PLAY_PUBLISHED,
            )

    # 已撤销会话返回 None
    auth.revoke_session(fixture.engine, student_token)
    assert (
        permissions.require_session_course_permission(
            fixture.engine, student_token, fixture.course_id, permissions.CourseAction.VIDEO_PLAY_PUBLISHED,
        )
        is None
    )

    # 已过期会话返回 None
    _, expired_token = auth.start_session(fixture.engine, fixture.student.username, fixture.password)
    with fixture.engine.begin() as connection:
        connection.execute(
            models.login_sessions.update()
            .where(models.login_sessions.c.token_digest == auth._token_digest(expired_token))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert (
        permissions.require_session_course_permission(
            fixture.engine, expired_token, fixture.course_id, permissions.CourseAction.VIDEO_PLAY_PUBLISHED,
        )
        is None
    )

    # 已停用账号返回 None
    _, deactivated_token = auth.start_session(fixture.engine, fixture.student.username, fixture.password)
    with fixture.engine.begin() as connection:
        connection.execute(
            models.users.update()
            .where(models.users.c.id == fixture.student.id)
            .values(is_active=False)
        )
    assert (
        permissions.require_session_course_permission(
            fixture.engine, deactivated_token, fixture.course_id, permissions.CourseAction.VIDEO_PLAY_PUBLISHED,
        )
        is None
    )


def test_search_error_precedence_with_invalid_query_params(search_env):
    fixture = search_env
    search_url = _search_url(fixture.course_id)

    # 未登录优先返回 401（即使 page=0 或缺少 keyword）
    _assert_error(fixture.client.get(search_url, params={"keyword": _KEYWORD, "page": 0}), 401, "AUTH_REQUIRED")
    _assert_error(fixture.client.get(search_url), 401, "AUTH_REQUIRED")

    # 非课程成员优先返回 403（即使 page=0）
    _sign_in(fixture.client, fixture.outsider, fixture.password)
    _assert_error(fixture.client.get(search_url, params={"keyword": _KEYWORD, "page": 0}), 403, "FORBIDDEN")

    # 合法学生参数错误返回 422
    _sign_in(fixture.client, fixture.student, fixture.password)
    _assert_error(fixture.client.get(search_url, params={"keyword": _KEYWORD, "page": 0}), 422, "INVALID_REQUEST")
