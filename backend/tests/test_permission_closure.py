"""#27 / V3-07 全系统权限闭环：跨课程、未发布内容、越权写入与动态撤权。"""

from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa

from app import auth_routes, course_member_routes, course_routes, courses, models
from app.main import create_app
from tests.support import add_course, add_member, add_user, add_video
from tests.test_course_routes import ORIGIN, sign_in
from tests.test_subtitle_review import prepare

KEYWORD = "偏微分方程"
EDIT_SEGMENT = {
    "expected_version": 2,
    "text": "修订后的偏微分方程",
    "start_seconds": 121,
    "end_seconds": 123.5,
    "acknowledge_access_suspension": True,
}
EDIT_CHAPTER = {
    "expected_version": 1,
    "title": "差分法",
    "summary": "用相邻函数值近似导数。",
    "start_seconds": 301.5,
    "end_seconds": 622,
}


def _add_content(engine, video_id, teacher_id, *, text, start=0, end=10, title="第一章", summary="合成摘要"):
    now = datetime.now(UTC)
    auth_id, task_id, segment_id, chapter_id = uuid4(), uuid4(), uuid4(), uuid4()
    with engine.begin() as db:
        db.execute(models.external_processing_authorizations.insert().values(
            authorization_id=auth_id,
            video_id=video_id,
            confirmed_by=teacher_id,
            confirmed_at=now,
            services=["asr", "llm"],
            data_categories=["audio", "subtitle_text"],
            purpose="subtitle_and_chapter_generation",
        ))
        db.execute(models.generation_tasks.insert().values(
            task_id=task_id,
            video_id=video_id,
            attempt_no=1,
            progress="succeeded",
            authorization_id=auth_id,
            started_at=now,
            finished_at=now,
        ))
        db.execute(models.subtitle_segments.insert().values(
            segment_id=segment_id,
            video_id=video_id,
            generation_task_id=task_id,
            sequence_no=1,
            text=text,
            start_seconds=Decimal(str(start)),
            end_seconds=Decimal(str(end)),
            confirmation="confirmed",
            version=1,
            updated_at=now,
        ))
        db.execute(models.chapters.insert().values(
            chapter_id=chapter_id,
            video_id=video_id,
            generation_task_id=task_id,
            sequence_no=1,
            title=title,
            summary=summary,
            start_seconds=Decimal(str(start)),
            end_seconds=Decimal(str(end)),
            confirmation="confirmed",
            version=1,
            updated_at=now,
        ))
    return segment_id, chapter_id


def _set_video(engine, video_id, **values):
    with engine.begin() as db:
        db.execute(models.videos.update().where(models.videos.c.video_id == video_id).values(**values))


def _write_media(tmp_path, course_id, video_id, payload=b"0123456789" * 10):
    path = tmp_path / str(course_id) / f"{video_id}.mp4"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


@contextmanager
def _signed_in(app, engine, identity):
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        sign_in(client, engine, identity)
        yield client


def _assert_error(response, status, code):
    assert response.status_code == status, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"code": code}}


@pytest.fixture(params=["engine", pytest.param("postgres_engine", marks=pytest.mark.postgres)])
def closure(request, monkeypatch, tmp_path):
    engine = request.getfixturevalue(request.param)
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    monkeypatch.setattr(course_member_routes, "get_engine", lambda: engine)
    monkeypatch.setattr(course_routes, "_course_engine", lambda: engine)
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))

    data = prepare(engine)
    with engine.begin() as db:
        db.execute(
            models.chapters.update()
            .where(models.chapters.c.chapter_id == data.chapter)
            .values(confirmation="confirmed", start_seconds=Decimal("300"), end_seconds=Decimal("600"))
        )
    _write_media(tmp_path, data.course, data.video)
    data.base = f"/api/courses/{data.course}/videos/{data.video}"

    other_teacher = add_user(engine, "closure-other-teacher", can_create_course=True)
    other_course = add_course(engine, other_teacher)
    other_student = add_member(engine, other_course, courses.CourseRole.STUDENT, other_teacher)
    other_video = add_video(engine, other_course, other_teacher.id, status="published")
    other_segment, other_chapter = _add_content(
        engine, other_video, other_teacher.id, text="偏微分方程其他课程",
    )
    _set_video(
        engine,
        other_video,
        duration_seconds=Decimal("3600"),
        published_at=datetime.now(UTC),
        content_version=1,
    )
    _write_media(tmp_path, other_course, other_video, b"abcdefghij" * 10)
    other_base = f"/api/courses/{other_course}/videos/{other_video}"

    draft_video = add_video(engine, data.course, data.teacher.id, status="draft")
    draft_segment, draft_chapter = _add_content(
        engine, draft_video, data.teacher.id, text="偏微分方程草稿",
    )
    pending_video = add_video(engine, data.course, data.teacher.id, status="pending_review")
    pending_segment, pending_chapter = _add_content(
        engine, pending_video, data.teacher.id, text="偏微分方程待审核",
    )
    for video in (draft_video, pending_video):
        _set_video(engine, video, duration_seconds=Decimal("3600"))

    app = create_app()
    yield SimpleNamespace(
        **vars(data),
        app=app,
        other_teacher=other_teacher,
        other_course=other_course,
        other_student=other_student,
        other_video=other_video,
        other_segment=other_segment,
        other_chapter=other_chapter,
        other_base=other_base,
        draft_video=draft_video,
        draft_segment=draft_segment,
        draft_chapter=draft_chapter,
        pending_video=pending_video,
        pending_segment=pending_segment,
        pending_chapter=pending_chapter,
    )


def test_student_cross_course_isolation_blocks_all_v03_surfaces(closure):
    c = closure
    with _signed_in(c.app, c.engine, c.student) as client:
        other = f"/api/courses/{c.other_course}"
        _assert_error(client.get(other), 403, "FORBIDDEN")
        _assert_error(client.get(f"{other}/published-videos"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{other}/videos"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{other}/subtitle-search", params={"keyword": KEYWORD}), 403, "FORBIDDEN")
        _assert_error(client.get(f"{c.other_base}/subtitle-segments"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{c.other_base}/chapters"), 403, "FORBIDDEN")
        _assert_error(
            client.get(f"{c.other_base}/subtitle-segments/{c.other_segment}/context"), 403, "FORBIDDEN",
        )
        _assert_error(
            client.get(f"{c.other_base}/subtitle-segments/{c.other_segment}/position"), 403, "FORBIDDEN",
        )
        _assert_error(
            client.get(f"{c.other_base}/chapters/{c.other_chapter}/position"), 403, "FORBIDDEN",
        )
        _assert_error(client.get(f"{c.other_base}/playback"), 403, "FORBIDDEN")
        _assert_error(
            client.get(f"{c.other_base}/playback", headers={"Range": "bytes=0-9"}), 403, "FORBIDDEN",
        )
        _assert_error(
            client.post(f"{other}/feedback", json={
                "target_type": "subtitle_segment",
                "target_id": str(c.other_segment),
                "content": "跨课反馈",
            }),
            403,
            "FORBIDDEN",
        )
        _assert_error(client.get(f"{other}/feedback"), 403, "FORBIDDEN")

        own = f"/api/courses/{c.course}"
        # 即使路径中的课程属于本人，视频或目标属于其他课程时也不能读取或写入。
        _assert_error(client.get(f"{own}/videos/{c.other_video}/playback"), 404, "VIDEO_NOT_FOUND")
        _assert_error(client.get(f"{own}/videos/{c.other_video}/subtitle-segments"), 404, "VIDEO_NOT_FOUND")
        _assert_error(client.get(f"{own}/videos/{c.other_video}/chapters"), 404, "VIDEO_NOT_FOUND")
        _assert_error(
            client.get(f"{own}/videos/{c.other_video}/subtitle-segments/{c.other_segment}/context"),
            404,
            "VIDEO_NOT_FOUND",
        )
        _assert_error(
            client.get(f"{own}/videos/{c.other_video}/subtitle-segments/{c.other_segment}/position"),
            404,
            "VIDEO_NOT_FOUND",
        )
        _assert_error(
            client.get(f"{own}/videos/{c.other_video}/chapters/{c.other_chapter}/position"),
            404,
            "VIDEO_NOT_FOUND",
        )
        _assert_error(
            client.post(f"{own}/feedback", json={
                "target_type": "subtitle_segment",
                "target_id": str(c.other_segment),
                "content": "跨课目标",
            }),
            404,
            "TARGET_NOT_FOUND",
        )

        detail = client.get(own)
        assert detail.status_code == 200 and detail.json()["id"] == str(c.course)
        published = client.get(f"{own}/published-videos")
        assert published.status_code == 200
        assert [item["video_id"] for item in published.json()["items"]] == [str(c.video)]
        search = client.get(f"{own}/subtitle-search", params={"keyword": KEYWORD})
        assert search.status_code == 200
        assert search.json()["total"] == 1
        assert [item["video_id"] for item in search.json()["items"]] == [str(c.video)]
        assert client.get(f"{own}/videos/{c.video}/subtitle-segments").status_code == 200
        assert client.get(f"{own}/videos/{c.video}/chapters").status_code == 200
        assert client.get(f"{own}/videos/{c.video}/subtitle-segments/{c.segment}/context").status_code == 200
        assert client.get(f"{own}/videos/{c.video}/subtitle-segments/{c.segment}/position").status_code == 200
        assert client.get(f"{own}/videos/{c.video}/chapters/{c.chapter}/position").status_code == 200
        assert client.get(f"{own}/videos/{c.video}/playback").status_code == 200
        assert client.get(
            f"{own}/videos/{c.video}/playback", headers={"Range": "bytes=0-9"},
        ).status_code == 206


def test_unauthenticated_requests_are_rejected_on_all_v03_surfaces(closure):
    c = closure
    with TestClient(c.app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        own = f"/api/courses/{c.course}"
        urls = [
            own,
            f"{own}/published-videos",
            f"{own}/videos",
            f"{own}/subtitle-search?keyword={KEYWORD}",
            f"{own}/videos/{c.video}/subtitle-segments",
            f"{own}/videos/{c.video}/chapters",
            f"{own}/videos/{c.video}/subtitle-segments/{c.segment}/context",
            f"{own}/videos/{c.video}/subtitle-segments/{c.segment}/position",
            f"{own}/videos/{c.video}/chapters/{c.chapter}/position",
            f"{own}/videos/{c.video}/playback",
            f"{own}/feedback",
            f"{own}/videos/{c.video}/review",
            f"{own}/videos/{c.video}/preview",
            f"{own}/members",
        ]
        for url in urls:
            _assert_error(client.get(url), 401, "AUTH_REQUIRED")
        _assert_error(
            client.post(f"{own}/feedback", json={
                "target_type": "subtitle_segment",
                "target_id": str(c.segment),
                "content": "未登录反馈",
            }),
            401,
            "AUTH_REQUIRED",
        )
        _assert_error(
            client.patch(f"{own}/feedback/{uuid4()}", json={"status": "handled"}), 401, "AUTH_REQUIRED",
        )


def test_role_boundaries_and_unpublished_content_isolation(closure):
    c = closure
    with _signed_in(c.app, c.engine, c.student) as client:
        own = f"/api/courses/{c.course}"
        _assert_error(client.get(f"{own}/videos"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{own}/members"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{own}/feedback"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{own}/videos/{c.video}/review"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{own}/videos/{c.video}/preview"), 403, "FORBIDDEN")
        _assert_error(
            client.patch(own, json={"title": "学生改名"}), 403, "FORBIDDEN",
        )
        _assert_error(
            client.post(f"{own}/videos/{c.video}/publication"), 403, "FORBIDDEN",
        )

        search = client.get(f"{own}/subtitle-search", params={"keyword": KEYWORD})
        assert search.status_code == 200
        assert search.json()["total"] == 1
        assert all(item["video_id"] == str(c.video) for item in search.json()["items"])
        published = client.get(f"{own}/published-videos")
        assert published.status_code == 200
        assert [item["video_id"] for item in published.json()["items"]] == [str(c.video)]

        for video, segment, chapter in (
            (c.draft_video, c.draft_segment, c.draft_chapter),
            (c.pending_video, c.pending_segment, c.pending_chapter),
        ):
            base = f"{own}/videos/{video}"
            _assert_error(client.get(f"{base}/playback"), 404, "VIDEO_NOT_FOUND")
            _assert_error(client.get(f"{base}/playback", headers={"Range": "bytes=0-9"}), 404, "VIDEO_NOT_FOUND")
            _assert_error(client.get(f"{base}/subtitle-segments"), 404, "VIDEO_NOT_FOUND")
            _assert_error(client.get(f"{base}/chapters"), 404, "VIDEO_NOT_FOUND")
            _assert_error(
                client.get(f"{base}/subtitle-segments/{segment}/context"), 404, "VIDEO_NOT_FOUND",
            )
            _assert_error(
                client.get(f"{base}/subtitle-segments/{segment}/position"), 404, "VIDEO_NOT_FOUND",
            )
            _assert_error(
                client.get(f"{base}/chapters/{chapter}/position"), 404, "VIDEO_NOT_FOUND",
            )
            for target_type, target_id in (
                ("subtitle_segment", segment),
                ("chapter", chapter),
            ):
                _assert_error(
                    client.post(f"{own}/feedback", json={
                        "target_type": target_type,
                        "target_id": str(target_id),
                        "content": "未发布反馈",
                    }),
                    409,
                    "CONTENT_NOT_PUBLISHED",
                )

    for actor in (c.teacher, c.ta):
        with _signed_in(c.app, c.engine, actor) as client:
            own = f"/api/courses/{c.course}"
            _assert_error(client.get(f"{own}/published-videos"), 403, "FORBIDDEN")
            _assert_error(client.get(f"{own}/subtitle-search", params={"keyword": KEYWORD}), 403, "FORBIDDEN")
            _assert_error(client.get(f"{own}/videos/{c.video}/subtitle-segments"), 403, "FORBIDDEN")
            _assert_error(client.get(f"{own}/videos/{c.video}/chapters"), 403, "FORBIDDEN")
            _assert_error(
                client.get(f"{own}/videos/{c.video}/subtitle-segments/{c.segment}/context"), 403, "FORBIDDEN",
            )
            _assert_error(
                client.get(f"{own}/videos/{c.video}/subtitle-segments/{c.segment}/position"), 403, "FORBIDDEN",
            )
            _assert_error(
                client.get(f"{own}/videos/{c.video}/chapters/{c.chapter}/position"), 403, "FORBIDDEN",
            )
            _assert_error(client.get(f"{own}/videos/{c.video}/playback"), 403, "FORBIDDEN")
            _assert_error(
                client.post(f"{own}/feedback", json={
                    "target_type": "subtitle_segment",
                    "target_id": str(c.segment),
                    "content": "非学生反馈",
                }),
                403,
                "FORBIDDEN",
            )


def test_cross_course_staff_writes_are_denied_without_mutating_target_course(closure):
    c = closure
    with _signed_in(c.app, c.engine, c.other_student) as client:
        created = client.post(f"/api/courses/{c.other_course}/feedback", json={
            "target_type": "subtitle_segment",
            "target_id": str(c.other_segment),
            "content": "外课待处理反馈",
        })
        assert created.status_code == 201
        feedback_id = UUID(created.json()["feedback_id"])

    def snapshot():
        with c.engine.connect() as db:
            title = db.execute(
                sa.select(models.courses.c.title).where(models.courses.c.id == c.other_course)
            ).scalar_one()
            video = db.execute(
                sa.select(models.videos.c.video_status, models.videos.c.content_version)
                .where(models.videos.c.video_id == c.other_video)
            ).one()
            segment = db.execute(
                sa.select(
                    models.subtitle_segments.c.text,
                    models.subtitle_segments.c.version,
                    models.subtitle_segments.c.start_seconds,
                    models.subtitle_segments.c.end_seconds,
                ).where(models.subtitle_segments.c.segment_id == c.other_segment)
            ).one()
            chapter = db.execute(
                sa.select(
                    models.chapters.c.title,
                    models.chapters.c.summary,
                    models.chapters.c.version,
                    models.chapters.c.start_seconds,
                    models.chapters.c.end_seconds,
                ).where(models.chapters.c.chapter_id == c.other_chapter)
            ).one()
            members = tuple(db.execute(
                sa.select(models.course_members.c.user_id, models.course_members.c.role)
                .where(models.course_members.c.course_id == c.other_course)
                .order_by(models.course_members.c.user_id)
            ).all())
            feedback = db.execute(
                sa.select(models.error_feedbacks.c.status, models.error_feedbacks.c.handled_by)
                .where(models.error_feedbacks.c.feedback_id == feedback_id)
            ).one()
        return title, video, segment, chapter, members, feedback

    before = snapshot()
    for actor in (c.teacher, c.ta):
        with _signed_in(c.app, c.engine, actor) as client:
            other = f"/api/courses/{c.other_course}"
            _assert_error(client.patch(other, json={"title": "越权改名"}), 403, "FORBIDDEN")
            _assert_error(
                client.post(f"{other}/members", json={"user_id": str(c.student.id), "role": "student"}),
                403,
                "FORBIDDEN",
            )
            _assert_error(client.delete(f"{other}/members/{c.other_student.id}"), 403, "FORBIDDEN")
            _assert_error(client.get(f"{other}/members"), 403, "FORBIDDEN")
            _assert_error(client.get(f"{other}/videos"), 403, "FORBIDDEN")
            _assert_error(client.get(f"{c.other_base}/review"), 403, "FORBIDDEN")
            _assert_error(client.get(f"{c.other_base}/preview"), 403, "FORBIDDEN")
            _assert_error(
                client.patch(f"{c.other_base}/subtitle-segments/{c.other_segment}", json=EDIT_SEGMENT),
                403,
                "FORBIDDEN",
            )
            _assert_error(
                client.patch(f"{c.other_base}/chapters/{c.other_chapter}", json=EDIT_CHAPTER),
                403,
                "FORBIDDEN",
            )
            _assert_error(
                client.post(f"{c.other_base}/review/confirmations", json={
                    "target_type": "subtitle_segment",
                    "confirm_all": True,
                    "expected_content_version": 1,
                }),
                403,
                "FORBIDDEN",
            )
            _assert_error(client.post(f"{c.other_base}/review/submissions"), 403, "FORBIDDEN")
            _assert_error(client.post(f"{c.other_base}/publication"), 403, "FORBIDDEN")
            _assert_error(
                client.patch(f"{other}/feedback/{feedback_id}", json={"status": "handled"}),
                403,
                "FORBIDDEN",
            )
            _assert_error(client.get(f"{other}/feedback"), 403, "FORBIDDEN")
            _assert_error(
                client.post(f"{c.other_base}/processing-authorization", json={
                    "services": ["asr", "llm"],
                    "data_categories": ["audio", "subtitle_text"],
                    "purpose": "subtitle_and_chapter_generation",
                }),
                403,
                "FORBIDDEN",
            )
            _assert_error(client.post(f"{c.other_base}/generation"), 403, "FORBIDDEN")
    assert snapshot() == before


def test_republish_isolation_and_restore_across_v03_surfaces(closure):
    c = closure
    with _signed_in(c.app, c.engine, c.student) as student, _signed_in(c.app, c.engine, c.ta) as ta, \
            _signed_in(c.app, c.engine, c.teacher) as teacher:
        own = f"/api/courses/{c.course}"
        base = f"{own}/videos/{c.video}"

        assert student.get(f"{own}/subtitle-search", params={"keyword": KEYWORD}).json()["total"] == 1
        assert student.get(f"{base}/subtitle-segments/{c.segment}/context").status_code == 200
        assert student.get(f"{base}/chapters").status_code == 200
        assert student.get(f"{base}/chapters/{c.chapter}/position").json()["start_seconds"] == 300
        assert student.get(f"{base}/playback").status_code == 200

        edited_segment = ta.patch(c.url, json=EDIT_SEGMENT)
        assert edited_segment.status_code == 200 and edited_segment.json()["access_suspended"]
        edited_chapter = ta.patch(f"{base}/chapters/{c.chapter}", json=EDIT_CHAPTER)
        assert edited_chapter.status_code == 200
        content_version = edited_chapter.json()["content_version"]

        hidden_search = student.get(f"{own}/subtitle-search", params={"keyword": KEYWORD})
        assert hidden_search.status_code == 200 and hidden_search.json()["total"] == 0
        assert hidden_search.json()["items"] == []
        hidden_published = student.get(f"{own}/published-videos")
        assert hidden_published.status_code == 200 and hidden_published.json()["items"] == []
        _assert_error(student.get(f"{base}/playback"), 404, "VIDEO_NOT_FOUND")
        _assert_error(student.get(f"{base}/playback", headers={"Range": "bytes=0-9"}), 404, "VIDEO_NOT_FOUND")
        _assert_error(student.get(f"{base}/subtitle-segments"), 404, "VIDEO_NOT_FOUND")
        _assert_error(student.get(f"{base}/chapters"), 404, "VIDEO_NOT_FOUND")
        _assert_error(
            student.get(f"{base}/subtitle-segments/{c.segment}/context"), 404, "VIDEO_NOT_FOUND",
        )
        _assert_error(
            student.get(f"{base}/subtitle-segments/{c.segment}/position"), 404, "VIDEO_NOT_FOUND",
        )
        _assert_error(
            student.get(f"{base}/chapters/{c.chapter}/position"), 404, "VIDEO_NOT_FOUND",
        )
        for target_type, target_id in (
            ("subtitle_segment", c.segment),
            ("chapter", c.chapter),
        ):
            _assert_error(
                student.post(f"{own}/feedback", json={
                    "target_type": target_type,
                    "target_id": str(target_id),
                    "content": "重审期间反馈",
                }),
                409,
                "CONTENT_NOT_PUBLISHED",
            )
        # 教师和助教在重审期间仍可预览，但学生端所有入口保持隔离。
        assert teacher.get(f"{base}/preview").status_code == 200

        for target in ("subtitle_segment", "chapter"):
            confirmed = teacher.post(f"{base}/review/confirmations", json={
                "target_type": target,
                "confirm_all": True,
                "expected_content_version": content_version,
            })
            assert confirmed.status_code == 200 and confirmed.json()["confirmed_count"] == 1
        assert teacher.post(f"{base}/publication").status_code == 200

        restored_search = student.get(f"{own}/subtitle-search", params={"keyword": KEYWORD})
        assert restored_search.status_code == 200
        assert restored_search.json()["total"] == 1
        assert restored_search.json()["items"][0]["start_seconds"] == 121.0
        context = student.get(f"{base}/subtitle-segments/{c.segment}/context")
        assert context.status_code == 200 and context.json()["items"][0]["text"] == "修订后的偏微分方程"
        assert student.get(f"{base}/chapters").json()["items"][0]["title"] == "差分法"
        assert student.get(f"{base}/subtitle-segments/{c.segment}/position").json()["start_seconds"] == 121.0
        assert student.get(f"{base}/chapters/{c.chapter}/position").json()["start_seconds"] == 301.5
        assert student.get(f"{base}/playback").status_code == 200
        for target_type, target_id in (
            ("subtitle_segment", c.segment),
            ("chapter", c.chapter),
        ):
            created = student.post(f"{own}/feedback", json={
                "target_type": target_type,
                "target_id": str(target_id),
                "content": "重新发布后的反馈",
            })
            assert created.status_code == 201, created.text


def test_student_revocation_immediately_blocks_all_v03_surfaces(closure):
    c = closure
    with _signed_in(c.app, c.engine, c.student) as client:
        own = f"/api/courses/{c.course}"
        base = f"{own}/videos/{c.video}"
        assert client.get(f"{own}/subtitle-search", params={"keyword": KEYWORD}).json()["total"] == 1
        assert client.get(f"{base}/subtitle-segments/{c.segment}/context").status_code == 200
        assert client.get(f"{base}/chapters/{c.chapter}/position").status_code == 200
        assert client.get(f"{base}/playback").status_code == 200
        created = client.post(f"{own}/feedback", json={
            "target_type": "subtitle_segment",
            "target_id": str(c.segment),
            "content": "撤权前反馈",
        })
        assert created.status_code == 201

        courses.revoke_course_role(c.engine, c.course, c.student.id)

        _assert_error(client.get(own), 403, "FORBIDDEN")
        _assert_error(client.get(f"{own}/published-videos"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{own}/videos"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{own}/subtitle-search", params={"keyword": KEYWORD}), 403, "FORBIDDEN")
        _assert_error(client.get(f"{base}/subtitle-segments"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{base}/chapters"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{base}/subtitle-segments/{c.segment}/context"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{base}/subtitle-segments/{c.segment}/position"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{base}/chapters/{c.chapter}/position"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{base}/playback"), 403, "FORBIDDEN")
        _assert_error(client.get(f"{base}/playback", headers={"Range": "bytes=0-9"}), 403, "FORBIDDEN")
        _assert_error(client.post(f"{own}/feedback", json={
            "target_type": "chapter",
            "target_id": str(c.chapter),
            "content": "撤权后反馈",
        }), 403, "FORBIDDEN")


def test_staff_revocation_blocks_review_feedback_and_management(closure):
    c = closure
    with _signed_in(c.app, c.engine, c.student) as student:
        created = student.post(f"/api/courses/{c.course}/feedback", json={
            "target_type": "subtitle_segment",
            "target_id": str(c.segment),
            "content": "待助教处理反馈",
        })
        assert created.status_code == 201
        feedback_id = UUID(created.json()["feedback_id"])

    with _signed_in(c.app, c.engine, c.ta) as ta:
        own = f"/api/courses/{c.course}"
        base = f"{own}/videos/{c.video}"
        assert ta.get(f"{base}/review").status_code == 200
        courses.revoke_course_role(c.engine, c.course, c.ta.id)

        _assert_error(ta.get(f"{base}/review"), 403, "FORBIDDEN")
        _assert_error(ta.get(f"{base}/preview"), 403, "FORBIDDEN")
        _assert_error(ta.get(f"{own}/videos"), 403, "FORBIDDEN")
        _assert_error(ta.get(f"{own}/members"), 403, "FORBIDDEN")
        _assert_error(ta.patch(c.url, json=EDIT_SEGMENT), 403, "FORBIDDEN")
        _assert_error(ta.patch(f"{base}/chapters/{c.chapter}", json=EDIT_CHAPTER), 403, "FORBIDDEN")
        _assert_error(ta.post(f"{base}/review/confirmations", json={
            "target_type": "subtitle_segment",
            "confirm_all": True,
            "expected_content_version": 7,
        }), 403, "FORBIDDEN")
        _assert_error(ta.post(f"{base}/review/submissions"), 403, "FORBIDDEN")
        _assert_error(ta.post(f"{base}/publication"), 403, "FORBIDDEN")
        _assert_error(ta.get(f"{own}/feedback"), 403, "FORBIDDEN")
        _assert_error(ta.patch(f"{own}/feedback/{feedback_id}", json={"status": "handled"}), 403, "FORBIDDEN")

    with c.engine.connect() as db:
        status = db.execute(
            sa.select(models.error_feedbacks.c.status).where(
                models.error_feedbacks.c.feedback_id == feedback_id
            )
        ).scalar_one()
        segment = db.execute(
            sa.select(models.subtitle_segments.c.text, models.subtitle_segments.c.version)
            .where(models.subtitle_segments.c.segment_id == c.segment)
        ).one()
    assert status == "pending"
    assert segment == ("偏微分方程", 2)
