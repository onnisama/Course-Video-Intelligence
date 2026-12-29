"""#19 错误反馈提交、列表查询、处理、权限隔离与数据约束回归测试。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app import auth, auth_routes, courses, error_feedback, models, permissions
from app.engine import EngineUnavailable
from app.main import create_app
from tests.support import add_course, add_member, add_user, add_video

ORIGIN = "http://127.0.0.1:5173"


def _seed_video_with_content(
    engine,
    course_id: UUID,
    teacher_id: UUID,
    *,
    title: str,
    status: str = "published",
    confirmation: str = "confirmed",
    segment_texts: list[str] | None = None,
    chapter_titles: list[str] | None = None,
):
    video_id = add_video(engine, course_id, teacher_id, status=status)
    now = datetime(2026, 12, 29, 8, 0, 0, tzinfo=UTC)
    auth_id = uuid4()
    task_id = uuid4()
    seg_texts = segment_texts or ["下面讨论偏微分方程的数值解。", "接下来推导有限差分法的稳定性条件。"]
    chap_titles = chapter_titles or ["第一章 偏微分方程简介", "第二章 有限差分法"]
    segments: list[UUID] = []
    chapters: list[UUID] = []

    with engine.begin() as connection:
        connection.execute(
            models.videos.update()
            .where(models.videos.c.video_id == video_id)
            .values(
                title=title,
                duration_seconds=Decimal("3600"),
                content_version=0,
                published_at=now if status == "published" else None,
            )
        )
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
        for index, text in enumerate(seg_texts, 1):
            seg_id = uuid4()
            segments.append(seg_id)
            connection.execute(
                models.subtitle_segments.insert().values(
                    segment_id=seg_id,
                    video_id=video_id,
                    generation_task_id=task_id,
                    sequence_no=index,
                    text=text,
                    start_seconds=Decimal((index - 1) * 100),
                    end_seconds=Decimal(index * 100),
                    confirmation=confirmation,
                    version=1,
                    updated_at=now + timedelta(minutes=1),
                )
            )
        for index, chap_title in enumerate(chap_titles, 1):
            chap_id = uuid4()
            chapters.append(chap_id)
            connection.execute(
                models.chapters.insert().values(
                    chapter_id=chap_id,
                    video_id=video_id,
                    generation_task_id=task_id,
                    sequence_no=index,
                    title=chap_title,
                    summary=f"{chap_title} 的详细摘要说明。",
                    start_seconds=Decimal((index - 1) * 600),
                    end_seconds=Decimal(index * 600),
                    confirmation=confirmation,
                    version=1,
                    updated_at=now + timedelta(minutes=1),
                )
            )

    return SimpleNamespace(video_id=video_id, segments=segments, chapters=chapters, title=title)


@pytest.fixture
def env(engine, monkeypatch):
    teacher = add_user(engine, "fb-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    ta = add_member(engine, course_id, courses.CourseRole.TA, teacher)
    student = add_member(engine, course_id, courses.CourseRole.STUDENT, teacher)
    student2 = add_member(engine, course_id, courses.CourseRole.STUDENT, teacher)
    outsider = add_user(engine, "fb-outsider")

    other_teacher = add_user(engine, "fb-other-teacher", can_create_course=True)
    other_course_id = add_course(engine, other_teacher)
    other_student = add_member(engine, other_course_id, courses.CourseRole.STUDENT, other_teacher)

    published_v1 = _seed_video_with_content(
        engine,
        course_id,
        teacher.id,
        title="第 3 讲 偏微分方程",
        status="published",
        confirmation="confirmed",
        segment_texts=[
            "这是一段超过八十字的超长字幕文本用于测试截取逻辑" + "字" * 80,
            "第二条字幕片段正文。",
        ],
        chapter_titles=["第一章 偏微分方程概述", "第二章 边界条件与数值方法"],
    )
    published_v2 = _seed_video_with_content(
        engine,
        course_id,
        teacher.id,
        title="第 4 讲 有限元基础",
        status="published",
        confirmation="confirmed",
    )
    pending_video = _seed_video_with_content(
        engine,
        course_id,
        teacher.id,
        title="第 5 讲 待审核视频",
        status="pending_review",
        confirmation="confirmed",
    )
    draft_video = _seed_video_with_content(
        engine,
        course_id,
        teacher.id,
        title="第 6 讲 草稿视频",
        status="draft",
        confirmation="confirmed",
    )
    other_video = _seed_video_with_content(
        engine,
        other_course_id,
        other_teacher.id,
        title="其他课程已发布视频",
        status="published",
        confirmation="confirmed",
    )

    state = SimpleNamespace(
        engine=engine,
        teacher=teacher,
        ta=ta,
        student=student,
        student2=student2,
        outsider=outsider,
        other_teacher=other_teacher,
        other_student=other_student,
        actor=student,
        course_id=course_id,
        other_course_id=other_course_id,
        v1=published_v1,
        v2=published_v2,
        pending_video=pending_video,
        draft_video=draft_video,
        other_video=other_video,
        feedback_url=f"/api/courses/{course_id}/feedback",
        handle_url=lambda fid: f"/api/courses/{course_id}/feedback/{fid}",
        other_feedback_url=f"/api/courses/{other_course_id}/feedback",
    )

    def _fake_session(_token: str | None) -> auth_routes.AuthenticatedSession:
        if state.actor is None:
            raise auth_routes._error(401, "AUTH_REQUIRED")
        return auth_routes.AuthenticatedSession(state.actor, engine)

    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    monkeypatch.setattr(auth_routes, "require_authenticated_session", _fake_session)

    with TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        state.client = client
        yield state


def test_submit_list_and_handle_subtitle_and_chapter_feedback(env):
    # 1. 学生对字幕片段与章节分别提交反馈（含首尾 Unicode 空白裁剪）
    seg_resp = env.client.post(
        env.feedback_url,
        json={
            "target_type": "subtitle_segment",
            "target_id": str(env.v1.segments[0]),
            "content": "  \u3000术语识别错误\t\n ",
        },
    )
    assert seg_resp.status_code == 201
    assert seg_resp.headers["cache-control"] == "no-store"
    seg_body = seg_resp.json()
    assert seg_body["target_type"] == "subtitle_segment"
    assert seg_body["target_id"] == str(env.v1.segments[0])
    assert seg_body["content"] == "术语识别错误"
    assert seg_body["status"] == "pending"
    assert seg_body["submitted_at"].endswith("Z")

    chap_resp = env.client.post(
        env.feedback_url,
        json={
            "target_type": "chapter",
            "target_id": str(env.v1.chapters[0]),
            "content": "章节起止时间与讲解不符",
        },
    )
    assert chap_resp.status_code == 201
    chap_body = chap_resp.json()
    assert chap_body["target_type"] == "chapter"
    assert chap_body["target_id"] == str(env.v1.chapters[0])

    # 2. 教师与助教均可读取列表，校验字幕摘录截断 80 字、章节标题全量、提交人与未处理计数
    for actor in (env.teacher, env.ta):
        env.actor = actor
        list_resp = env.client.get(env.feedback_url)
        assert list_resp.status_code == 200
        assert list_resp.headers["cache-control"] == "no-store"
        data = list_resp.json()
        assert data["page"] == 1
        assert data["page_size"] == 50
        assert data["total"] == 2
        assert data["pending_total"] == 2
        by_id = {item["feedback_id"]: item for item in data["items"]}
        seg_item = by_id[seg_body["feedback_id"]]
        assert seg_item["video_id"] == str(env.v1.video_id)
        assert seg_item["video_title"] == env.v1.title
        assert len(seg_item["target_excerpt"]) == 80
        assert seg_item["submitted_by"] == env.student.username
        assert seg_item["handled_by"] is None
        assert seg_item["handled_at"] is None
        chap_item = by_id[chap_body["feedback_id"]]
        assert chap_item["target_excerpt"] == "第一章 偏微分方程概述"

    # 3. 助教标记字幕反馈为已处理，随后教师重复标记保持幂等（不覆盖处理人/时间、不改变视频发布状态）
    env.actor = env.ta
    handled = env.client.patch(env.handle_url(seg_body["feedback_id"]), json={"status": "handled"})
    assert handled.status_code == 200
    assert handled.headers["cache-control"] == "no-store"
    handled_body = handled.json()
    assert handled_body["feedback_id"] == seg_body["feedback_id"]
    assert handled_body["status"] == "handled"
    assert handled_body["handled_by"] == env.ta.username
    assert handled_body["handled_at"].endswith("Z")

    env.actor = env.teacher
    repeat = env.client.patch(env.handle_url(seg_body["feedback_id"]), json={"status": "handled"})
    assert repeat.status_code == 200
    assert repeat.json() == handled_body

    with env.engine.connect() as conn:
        video = conn.execute(
            sa.select(models.videos.c.video_status, models.videos.c.content_version).where(
                models.videos.c.video_id == env.v1.video_id
            )
        ).one()
        rev_count = conn.scalar(sa.select(sa.func.count()).select_from(models.revision_logs))
    assert video.video_status == "published"
    assert video.content_version == 0
    assert rev_count == 0


def test_duplicate_pending_throttling_and_resubmit_after_handled(env):
    # 字幕片段限流 + 独立目标/独立学生互不干扰 + 处理后再提交
    first_seg = env.client.post(
        env.feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "第一次反馈"},
    )
    assert first_seg.status_code == 201
    first_seg_id = first_seg.json()["feedback_id"]

    dup_seg = env.client.post(
        env.feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "重复提交"},
    )
    assert dup_seg.status_code == 409
    assert dup_seg.headers["cache-control"] == "no-store"
    assert dup_seg.json() == {"detail": {"code": "FEEDBACK_ALREADY_PENDING", "feedback_id": first_seg_id}}

    # 同一学生对同一视频另一片段与另一章节可正常提交
    other_seg = env.client.post(
        env.feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[1]), "content": "另一条字幕"},
    )
    assert other_seg.status_code == 201
    first_chap = env.client.post(
        env.feedback_url,
        json={"target_type": "chapter", "target_id": str(env.v1.chapters[0]), "content": "章节初次反馈"},
    )
    assert first_chap.status_code == 201
    first_chap_id = first_chap.json()["feedback_id"]

    dup_chap = env.client.post(
        env.feedback_url,
        json={"target_type": "chapter", "target_id": str(env.v1.chapters[0]), "content": "章节重复提交"},
    )
    assert dup_chap.status_code == 409
    assert dup_chap.json() == {"detail": {"code": "FEEDBACK_ALREADY_PENDING", "feedback_id": first_chap_id}}

    # 另一名学生可独立对同一目标提交，不暴露第一位学生的 feedback_id
    env.actor = env.student2
    s2_seg = env.client.post(
        env.feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "学生2反馈"},
    )
    assert s2_seg.status_code == 201
    assert s2_seg.json()["feedback_id"] != first_seg_id

    # 教师将第一位学生的两条反馈标记为已处理后，第一位学生可再次提交并继续受限流保护
    env.actor = env.teacher
    assert env.client.patch(env.handle_url(first_seg_id), json={"status": "handled"}).status_code == 200
    assert env.client.patch(env.handle_url(first_chap_id), json={"status": "handled"}).status_code == 200

    env.actor = env.student
    second_seg = env.client.post(
        env.feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "处理后再次反馈"},
    )
    assert second_seg.status_code == 201
    second_seg_id = second_seg.json()["feedback_id"]
    assert second_seg_id != first_seg_id

    third_seg = env.client.post(
        env.feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "再次被限流"},
    )
    assert third_seg.status_code == 409
    assert third_seg.json() == {"detail": {"code": "FEEDBACK_ALREADY_PENDING", "feedback_id": second_seg_id}}

    second_chap = env.client.post(
        env.feedback_url,
        json={"target_type": "chapter", "target_id": str(env.v1.chapters[0]), "content": "章节处理后再次反馈"},
    )
    assert second_chap.status_code == 201


def test_content_revisions_keep_stable_ids_and_refresh_live_excerpt(env):
    seg_id = env.v1.segments[0]
    chap_id = env.v1.chapters[0]

    seg_fb = env.client.post(
        env.feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(seg_id), "content": "字幕需修正"},
    ).json()
    chap_fb = env.client.post(
        env.feedback_url,
        json={"target_type": "chapter", "target_id": str(chap_id), "content": "章节标题需修正"},
    ).json()

    # 修订字幕文本与时间戳、修订章节标题/时间/摘要后，视频回到 pending_review，原 ID 不变
    env.actor = env.ta
    seg_edit = env.client.patch(
        f"/api/courses/{env.course_id}/videos/{env.v1.video_id}/subtitle-segments/{seg_id}",
        json={
            "expected_version": 1,
            "text": "修订后的最新字幕正文",
            "start_seconds": 10.0,
            "end_seconds": 50.0,
            "acknowledge_access_suspension": True,
        },
    )
    assert seg_edit.status_code == 200
    assert seg_edit.json()["segment"]["segment_id"] == str(seg_id)

    chap_edit = env.client.patch(
        f"/api/courses/{env.course_id}/videos/{env.v1.video_id}/chapters/{chap_id}",
        json={
            "expected_version": 1,
            "title": "修订后的最新章节标题",
            "summary": "修订后的最新摘要。",
            "start_seconds": 5.0,
            "end_seconds": 500.0,
        },
    )
    assert chap_edit.status_code == 200
    assert chap_edit.json()["chapter"]["chapter_id"] == str(chap_id)

    # 重审期间，教师/助教仍能在反馈列表中看到原反馈且摘录已实时更新为最新内容
    listing = env.client.get(env.feedback_url).json()
    by_id = {item["feedback_id"]: item for item in listing["items"]}
    assert by_id[seg_fb["feedback_id"]]["target_id"] == str(seg_id)
    assert by_id[seg_fb["feedback_id"]]["target_excerpt"] == "修订后的最新字幕正文"
    assert by_id[chap_fb["feedback_id"]]["target_id"] == str(chap_id)
    assert by_id[chap_fb["feedback_id"]]["target_excerpt"] == "修订后的最新章节标题"

    # 重审期间学生尝试提交新反馈须被 409 CONTENT_NOT_PUBLISHED 拒绝
    env.actor = env.student2
    blocked = env.client.post(
        env.feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(seg_id), "content": "重审中不可提交"},
    )
    assert blocked.status_code == 409
    assert blocked.json() == {"detail": {"code": "CONTENT_NOT_PUBLISHED"}}


def test_list_filters_stable_pagination_and_huge_page(env):
    # 直接插入带相同 submitted_at 的多条反馈，验证稳定排序与筛选
    same_time = datetime(2026, 12, 29, 9, 0, 0, tzinfo=UTC)
    earlier_time = datetime(2026, 12, 29, 8, 30, 0, tzinfo=UTC)
    fb_ids = sorted([uuid4(), uuid4(), uuid4()], reverse=True)
    handled_id = uuid4()
    other_course_fb = uuid4()

    with env.engine.begin() as conn:
        conn.execute(
            models.error_feedbacks.insert(),
            [
                {
                    "feedback_id": fb_ids[0],
                    "segment_id": env.v1.segments[0],
                    "chapter_id": None,
                    "submitted_by": env.student.id,
                    "content": "同秒记录 A",
                    "status": "pending",
                    "submitted_at": same_time,
                    "handled_by": None,
                    "handled_at": None,
                },
                {
                    "feedback_id": fb_ids[1],
                    "segment_id": None,
                    "chapter_id": env.v1.chapters[0],
                    "submitted_by": env.student.id,
                    "content": "同秒记录 B",
                    "status": "pending",
                    "submitted_at": same_time,
                    "handled_by": None,
                    "handled_at": None,
                },
                {
                    "feedback_id": fb_ids[2],
                    "segment_id": env.v2.segments[0],
                    "chapter_id": None,
                    "submitted_by": env.student2.id,
                    "content": "较早记录 C",
                    "status": "pending",
                    "submitted_at": earlier_time,
                    "handled_by": None,
                    "handled_at": None,
                },
                {
                    "feedback_id": handled_id,
                    "segment_id": None,
                    "chapter_id": env.v2.chapters[0],
                    "submitted_by": env.student.id,
                    "content": "已处理记录 D",
                    "status": "handled",
                    "submitted_at": same_time + timedelta(minutes=1),
                    "handled_by": env.ta.id,
                    "handled_at": same_time + timedelta(minutes=2),
                },
                {
                    "feedback_id": other_course_fb,
                    "segment_id": env.other_video.segments[0],
                    "chapter_id": None,
                    "submitted_by": env.other_student.id,
                    "content": "外课干扰反馈",
                    "status": "pending",
                    "submitted_at": same_time + timedelta(minutes=5),
                    "handled_by": None,
                    "handled_at": None,
                },
            ],
        )

    env.actor = env.teacher
    # 默认 status=pending，稳定按 (submitted_at DESC, feedback_id DESC) 分页
    p1 = env.client.get(env.feedback_url, params={"page": 1, "page_size": 2}).json()
    p2 = env.client.get(env.feedback_url, params={"page": 2, "page_size": 2}).json()
    assert [item["feedback_id"] for item in p1["items"]] == [str(fb_ids[0]), str(fb_ids[1])]
    assert [item["feedback_id"] for item in p2["items"]] == [str(fb_ids[2])]
    assert p1["total"] == 3 and p1["pending_total"] == 3
    assert p2["total"] == 3 and p2["pending_total"] == 3

    # status=handled / all，pending_total 始终为全课未处理数 3
    only_handled = env.client.get(env.feedback_url, params={"status": "handled"}).json()
    assert [item["feedback_id"] for item in only_handled["items"]] == [str(handled_id)]
    assert only_handled["total"] == 1 and only_handled["pending_total"] == 3
    assert only_handled["items"][0]["handled_by"] == env.ta.username

    all_rows = env.client.get(env.feedback_url, params={"status": "all"}).json()
    assert all_rows["total"] == 4 and all_rows["pending_total"] == 3

    # target_type 过滤
    only_chapters = env.client.get(
        env.feedback_url, params={"status": "all", "target_type": "chapter"}
    ).json()
    assert {item["feedback_id"] for item in only_chapters["items"]} == {str(fb_ids[1]), str(handled_id)}
    assert only_chapters["pending_total"] == 3

    # video_id 过滤（本课视频 vs 非本课 UUID）
    v2_only = env.client.get(
        env.feedback_url, params={"status": "all", "video_id": str(env.v2.video_id)}
    ).json()
    assert {item["feedback_id"] for item in v2_only["items"]} == {str(fb_ids[2]), str(handled_id)}
    assert v2_only["pending_total"] == 3

    other_vid_resp = env.client.get(
        env.feedback_url, params={"status": "all", "video_id": str(env.other_video.video_id)}
    )
    assert other_vid_resp.status_code == 200
    assert other_vid_resp.json()["items"] == []
    assert other_vid_resp.json()["total"] == 0
    assert other_vid_resp.json()["pending_total"] == 3

    # 超大页码安全返回空列表
    huge_page = env.client.get(env.feedback_url, params={"page": 99999999999999999999, "page_size": 50})
    assert huge_page.status_code == 200
    assert huge_page.json()["items"] == []
    assert huge_page.json()["total"] == 3 and huge_page.json()["pending_total"] == 3


def test_permissions_origin_and_cross_course_isolation(env):
    # 先由外课学生提交一条外课反馈
    env.actor = env.other_student
    other_fb = env.client.post(
        env.other_feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(env.other_video.segments[0]), "content": "外课反馈"},
    )
    assert other_fb.status_code == 201
    other_fb_id = other_fb.json()["feedback_id"]

    # 未登录：三接口均 401 AUTH_REQUIRED
    env.actor = None
    assert env.client.post(
        env.feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "未登录"},
    ).status_code == 401
    assert env.client.get(env.feedback_url).status_code == 401
    assert env.client.patch(env.handle_url(other_fb_id), json={"status": "handled"}).status_code == 401

    # 跨源写请求：403 ORIGIN_FORBIDDEN
    env.actor = env.student
    bad_origin_post = env.client.post(
        env.feedback_url,
        headers={"Origin": "http://evil.example"},
        json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "跨源"},
    )
    assert bad_origin_post.status_code == 403
    assert bad_origin_post.json() == {"detail": {"code": "ORIGIN_FORBIDDEN"}}
    assert bad_origin_post.headers["cache-control"] == "no-store"

    env.actor = env.teacher
    bad_origin_patch = env.client.patch(
        env.handle_url(other_fb_id),
        headers={"Origin": "http://evil.example"},
        json={"status": "handled"},
    )
    assert bad_origin_patch.status_code == 403
    assert bad_origin_patch.json() == {"detail": {"code": "ORIGIN_FORBIDDEN"}}

    # 角色边界：教师/助教/非成员调用 POST 均 403 FORBIDDEN
    for actor in (env.teacher, env.ta, env.outsider, env.other_student):
        env.actor = actor
        resp = env.client.post(
            env.feedback_url,
            json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "越权提交"},
        )
        assert resp.status_code == 403
        assert resp.json() == {"detail": {"code": "FORBIDDEN"}}
        assert resp.headers["cache-control"] == "no-store"

    # 角色边界：学生/非成员/外课教师调用 GET / PATCH 均 403 FORBIDDEN
    for actor in (env.student, env.outsider, env.other_teacher):
        env.actor = actor
        assert env.client.get(env.feedback_url).status_code == 403
        patch_resp = env.client.patch(env.handle_url(other_fb_id), json={"status": "handled"})
        assert patch_resp.status_code == 403
        assert patch_resp.json() == {"detail": {"code": "FORBIDDEN"}}

    # 跨课隔离：本课学生提交外课目标 -> 404 TARGET_NOT_FOUND
    env.actor = env.student
    cross_submit = env.client.post(
        env.feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(env.other_video.segments[0]), "content": "跨课目标"},
    )
    assert cross_submit.status_code == 404
    assert cross_submit.json() == {"detail": {"code": "TARGET_NOT_FOUND"}}

    # 跨课隔离：本课教师处理外课反馈（含未处理与已处理）-> 404 FEEDBACK_NOT_FOUND，原反馈不变
    env.actor = env.teacher
    cross_handle = env.client.patch(env.handle_url(other_fb_id), json={"status": "handled"})
    assert cross_handle.status_code == 404
    assert cross_handle.json() == {"detail": {"code": "FEEDBACK_NOT_FOUND"}}

    # 外课教师先处理外课反馈后，本课教师再次跨课 PATCH 仍须 404，不泄露存在性或处理人
    env.actor = env.other_teacher
    assert env.client.patch(
        f"/api/courses/{env.other_course_id}/feedback/{other_fb_id}", json={"status": "handled"}
    ).status_code == 200
    env.actor = env.teacher
    cross_handled_again = env.client.patch(env.handle_url(other_fb_id), json={"status": "handled"})
    assert cross_handled_again.status_code == 404
    assert cross_handled_again.json() == {"detail": {"code": "FEEDBACK_NOT_FOUND"}}

    # 缺少 Origin 头（完全不带 Origin）写请求 -> 403 ORIGIN_FORBIDDEN
    with TestClient(create_app(), base_url=ORIGIN) as raw_client:
        env.actor = env.student
        no_origin_post = raw_client.post(
            env.feedback_url,
            json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "无来源头"},
        )
        assert no_origin_post.status_code == 403
        assert no_origin_post.json() == {"detail": {"code": "ORIGIN_FORBIDDEN"}}
        assert no_origin_post.headers["cache-control"] == "no-store"

        env.actor = env.teacher
        no_origin_patch = raw_client.patch(env.handle_url(str(uuid4())), json={"status": "handled"})
        assert no_origin_patch.status_code == 403
        assert no_origin_patch.json() == {"detail": {"code": "ORIGIN_FORBIDDEN"}}
        assert no_origin_patch.headers["cache-control"] == "no-store"

    # 不存在的课程 ID -> 三接口统一返回 403 FORBIDDEN（不泄露课程存在性）
    missing_course = uuid4()
    env.actor = env.student
    assert env.client.post(
        f"/api/courses/{missing_course}/feedback",
        json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "未知课程"},
    ).status_code == 403
    env.actor = env.teacher
    assert env.client.get(f"/api/courses/{missing_course}/feedback").status_code == 403
    assert env.client.patch(
        f"/api/courses/{missing_course}/feedback/{uuid4()}", json={"status": "handled"}
    ).status_code == 403

    # 显式验证 CourseAction.FEEDBACK_SUBMIT 角色矩阵
    assert permissions.require_course_permission(
        env.engine, env.student, env.course_id, permissions.CourseAction.FEEDBACK_SUBMIT
    ) is courses.CourseRole.STUDENT
    for denied_actor in (env.teacher, env.ta, env.outsider):
        with pytest.raises(courses.PermissionDenied):
            permissions.require_course_permission(
                env.engine, denied_actor, env.course_id, permissions.CourseAction.FEEDBACK_SUBMIT
            )

    # 停用账号（is_active=False）在权限校验层立即拒绝，且真实会话层返回 401
    with env.engine.begin() as conn:
        conn.execute(
            models.users.update().where(models.users.c.id == env.student2.id).values(is_active=False)
        )
    env.actor = env.student2
    assert env.client.post(
        env.feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "停用账号"},
    ).status_code == 403

    # 撤权后立即生效
    courses.revoke_course_role(env.engine, env.course_id, env.student.id)
    env.actor = env.student
    assert env.client.post(
        env.feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "撤权后"},
    ).status_code == 403

    courses.revoke_course_role(env.engine, env.course_id, env.ta.id)
    env.actor = env.ta
    assert env.client.get(env.feedback_url).status_code == 403
    assert env.client.patch(env.handle_url(str(uuid4())), json={"status": "handled"}).status_code == 403


def test_target_visibility_validation_and_unavailable_errors(env, monkeypatch):
    # 类型与 ID 错配、未知 ID -> 404 TARGET_NOT_FOUND
    for payload in (
        {"target_type": "subtitle_segment", "target_id": str(uuid4()), "content": "不存在"},
        {"target_type": "chapter", "target_id": str(env.v1.segments[0]), "content": "类型错配"},
        {"target_type": "subtitle_segment", "target_id": str(env.v1.chapters[0]), "content": "类型错配"},
    ):
        resp = env.client.post(env.feedback_url, json=payload)
        assert resp.status_code == 404
        assert resp.json() == {"detail": {"code": "TARGET_NOT_FOUND"}}

    # 未发布（draft / pending_review）或未确认内容 -> 409 CONTENT_NOT_PUBLISHED
    with env.engine.begin() as conn:
        conn.execute(
            models.subtitle_segments.update()
            .where(models.subtitle_segments.c.segment_id == env.v1.segments[1])
            .values(confirmation="pending")
        )
    for target_type, target_id in (
        ("subtitle_segment", env.draft_video.segments[0]),
        ("chapter", env.draft_video.chapters[0]),
        ("subtitle_segment", env.pending_video.segments[0]),
        ("chapter", env.pending_video.chapters[0]),
        ("subtitle_segment", env.v1.segments[1]),
    ):
        resp = env.client.post(
            env.feedback_url,
            json={"target_type": target_type, "target_id": str(target_id), "content": "未发布内容"},
        )
        assert resp.status_code == 409
        assert resp.json() == {"detail": {"code": "CONTENT_NOT_PUBLISHED"}}

    # 边界长度：恰好 200 字通过，201 字与空白/NUL/非法代理项/非法字段均返回 422 INVALID_REQUEST
    exact_200 = env.client.post(
        env.feedback_url,
        json={"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "  " + "字" * 200 + "  "},
    )
    assert exact_200.status_code == 201
    assert len(exact_200.json()["content"]) == 200

    invalid_bodies = [
        {"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": ""},
        {"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "   \u3000\u00a0\t\n  "},
        {"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "字" * 201},
        {"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "含空字节\x00拒绝"},
        {"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": 123},
        {"target_type": "video", "target_id": str(env.v1.segments[0]), "content": "非法类型"},
        {"target_type": "subtitle_segment", "target_id": "not-a-uuid", "content": "非法ID"},
        {"target_type": "subtitle_segment", "target_id": str(env.v1.segments[0]), "content": "多字段", "status": "handled"},
    ]
    for body in invalid_bodies:
        resp = env.client.post(env.feedback_url, json=body)
        assert resp.status_code == 422
        assert resp.json() == {"detail": {"code": "INVALID_REQUEST"}}
        assert resp.headers["cache-control"] == "no-store"

    surrogate_resp = env.client.post(
        env.feedback_url,
        headers={"Origin": ORIGIN, "Content-Type": "application/json"},
        content=f'{{"target_type":"chapter","target_id":"{env.v1.chapters[0]}","content":"bad\\ud800"}}'.encode(),
    )
    assert surrogate_resp.status_code == 422
    assert surrogate_resp.json() == {"detail": {"code": "INVALID_REQUEST"}}

    # GET 与 PATCH 参数校验
    env.actor = env.teacher
    for params in (
        {"status": "unknown"},
        {"target_type": "video"},
        {"video_id": "bad-uuid"},
        {"page": 0},
        {"page": -1},
        {"page_size": 0},
        {"page_size": 201},
    ):
        resp = env.client.get(env.feedback_url, params=params)
        assert resp.status_code == 422
        assert resp.json() == {"detail": {"code": "INVALID_REQUEST"}}
        assert resp.headers["cache-control"] == "no-store"

    for body in ({"status": "pending"}, {"status": "closed"}, {}, {"status": "handled", "extra": 1}):
        resp = env.client.patch(env.handle_url(str(uuid4())), json=body)
        assert resp.status_code == 422
        assert resp.json() == {"detail": {"code": "INVALID_REQUEST"}}

    # 503 COURSE_UNAVAILABLE 映射（AuthUnavailable / EngineUnavailable / SQLAlchemyError / 意外异常）
    def raise_sql(*_args, **_kwargs):
        raise SQLAlchemyError("db down")

    monkeypatch.setattr(error_feedback, "list_course_feedback", raise_sql)
    r_sql = env.client.get(env.feedback_url)
    assert r_sql.status_code == 503
    assert r_sql.json() == {"detail": {"code": "COURSE_UNAVAILABLE"}}
    assert r_sql.headers["cache-control"] == "no-store"

    def raise_engine(*_args, **_kwargs):
        raise EngineUnavailable("engine missing")

    monkeypatch.setattr(error_feedback, "handle_feedback", raise_engine)
    r_eng = env.client.patch(env.handle_url(str(uuid4())), json={"status": "handled"})
    assert r_eng.status_code == 503
    assert r_eng.json() == {"detail": {"code": "COURSE_UNAVAILABLE"}}
    assert r_eng.headers["cache-control"] == "no-store"

    def raise_unexpected(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(error_feedback, "list_course_feedback", raise_unexpected)
    r_err = env.client.get(env.feedback_url)
    assert r_err.status_code == 503
    assert r_err.json() == {"detail": {"code": "COURSE_UNAVAILABLE"}}
    assert r_err.headers["cache-control"] == "no-store"


def test_database_constraints_and_on_delete_restrict(env):
    now = datetime.now(UTC)
    invalid_rows = [
        # 两个目标均空
        {
            "feedback_id": uuid4(), "segment_id": None, "chapter_id": None,
            "submitted_by": env.student.id, "content": "无目标", "status": "pending",
            "submitted_at": now, "handled_by": None, "handled_at": None,
        },
        # 两个目标均非空
        {
            "feedback_id": uuid4(), "segment_id": env.v1.segments[0], "chapter_id": env.v1.chapters[0],
            "submitted_by": env.student.id, "content": "双目标", "status": "pending",
            "submitted_at": now, "handled_by": None, "handled_at": None,
        },
        # 空白说明（覆盖全部 Python str.isspace() Unicode 空白代表字符，含 U+2003/U+2028/U+2029/U+0085/U+205F）
        *(
            {
                "feedback_id": uuid4(), "segment_id": env.v1.segments[0], "chapter_id": None,
                "submitted_by": env.student.id, "content": blank, "status": "pending",
                "submitted_at": now, "handled_by": None, "handled_at": None,
            }
            for blank in (
                "   ", "\t", "\n", "\u0085", "\u00a0", "\u1680",
                "\u2003", "\u2028", "\u2029", "\u202f", "\u205f", "\u3000",
                " \t\n\u00a0\u2003\u2028\u3000 ",
            )
        ),
        # 超长说明
        {
            "feedback_id": uuid4(), "segment_id": env.v1.segments[0], "chapter_id": None,
            "submitted_by": env.student.id, "content": "x" * 201, "status": "pending",
            "submitted_at": now, "handled_by": None, "handled_at": None,
        },
        # 非法状态
        {
            "feedback_id": uuid4(), "segment_id": env.v1.segments[0], "chapter_id": None,
            "submitted_by": env.student.id, "content": "状态非法", "status": "closed",
            "submitted_at": now, "handled_by": None, "handled_at": None,
        },
        # pending 但有 handled_by
        {
            "feedback_id": uuid4(), "segment_id": env.v1.segments[0], "chapter_id": None,
            "submitted_by": env.student.id, "content": "pending联动", "status": "pending",
            "submitted_at": now, "handled_by": env.teacher.id, "handled_at": now,
        },
        # handled 但缺 handled_by / handled_at
        {
            "feedback_id": uuid4(), "segment_id": env.v1.segments[0], "chapter_id": None,
            "submitted_by": env.student.id, "content": "handled联动", "status": "handled",
            "submitted_at": now, "handled_by": None, "handled_at": None,
        },
    ]
    for bad in invalid_rows:
        with pytest.raises(IntegrityError):
            with env.engine.begin() as conn:
                conn.execute(models.error_feedbacks.insert().values(**bad))

    # ON DELETE RESTRICT 保护已被反馈引用的字幕片段与章节
    error_feedback.submit_feedback(
        env.engine,
        env.course_id,
        env.student.id,
        error_feedback.FeedbackCreateInput(
            target_type="subtitle_segment", target_id=env.v1.segments[0], content="保护片段",
        ),
    )
    error_feedback.submit_feedback(
        env.engine,
        env.course_id,
        env.student.id,
        error_feedback.FeedbackCreateInput(
            target_type="chapter", target_id=env.v1.chapters[0], content="保护章节",
        ),
    )
    with pytest.raises(IntegrityError):
        with env.engine.begin() as conn:
            conn.execute(
                models.subtitle_segments.delete().where(
                    models.subtitle_segments.c.segment_id == env.v1.segments[0]
                )
            )
    with pytest.raises(IntegrityError):
        with env.engine.begin() as conn:
            conn.execute(
                models.chapters.delete().where(models.chapters.c.chapter_id == env.v1.chapters[0])
            )


def test_submit_conflict_cleared_before_lookup_retries_cleanly_and_exhaustion_is_controlled(env, monkeypatch):
    """唯一冲突后若冲突行已被并发处理（回查为 None），应在有界重试内恢复成功，耗尽时返受控 503。"""
    seg_id = env.v1.segments[0]
    first = error_feedback.submit_feedback(
        env.engine,
        env.course_id,
        env.student.id,
        error_feedback.FeedbackCreateInput(target_type="subtitle_segment", target_id=seg_id, content="首条"),
    )

    # 场景 1：前两次预检查与回查模拟冲突行在回查瞬间被标记为 handled，第三次重试落库成功
    orig_find = error_feedback._find_pending_feedback_id
    calls = {"n": 0}

    def flaky_find(connection, *, student_id, target_type, target_id):
        calls["n"] += 1
        if calls["n"] == 1:
            return None  # 放行至 insert 触发唯一冲突
        if calls["n"] == 2:
            # 模拟冲突后、回查前教师恰好处理了 first
            error_feedback.handle_feedback(env.engine, env.course_id, first.feedback_id, env.teacher.id)
            return None
        return orig_find(connection, student_id=student_id, target_type=target_type, target_id=target_id)

    monkeypatch.setattr(error_feedback, "_find_pending_feedback_id", flaky_find)
    recovered = error_feedback.submit_feedback(
        env.engine,
        env.course_id,
        env.student.id,
        error_feedback.FeedbackCreateInput(target_type="subtitle_segment", target_id=seg_id, content="重试恢复"),
    )
    assert recovered.status == "pending"
    assert recovered.content == "重试恢复"
    assert recovered.feedback_id != first.feedback_id

    # 场景 2：若持续撞冲突且每次回查均为 None，耗尽重试后返回受控 FeedbackError(503)，不泄漏原始 IntegrityError
    monkeypatch.setattr(error_feedback, "_find_pending_feedback_id", lambda *_a, **_kw: None)
    with pytest.raises(error_feedback.FeedbackError) as exc_info:
        error_feedback.submit_feedback(
            env.engine,
            env.course_id,
            env.student.id,
            error_feedback.FeedbackCreateInput(target_type="subtitle_segment", target_id=seg_id, content="耗尽重试"),
        )
    assert exc_info.value.status_code == 503
    assert exc_info.value.detail == {"code": "COURSE_UNAVAILABLE"}


def test_deactivated_user_real_session_returns_401(engine, monkeypatch):
    """账号停用后，未绕过 auth.read_session 的真实会话请求须返回 401 AUTH_REQUIRED。"""
    teacher = add_user(engine, "deact-teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    student = auth.create_account(engine, "deact-student", "StrongPass#19")
    courses.grant_course_role(engine, course_id, student.id, courses.CourseRole.STUDENT, teacher.id)
    v = _seed_video_with_content(engine, course_id, teacher.id, title="停用会话视频")

    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    with TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        assert client.post("/api/auth/login", json={"username": student.username, "password": "StrongPass#19"}).status_code == 200
        with engine.begin() as conn:
            conn.execute(models.users.update().where(models.users.c.id == student.id).values(is_active=False))
        resp = client.post(
            f"/api/courses/{course_id}/feedback",
            json={"target_type": "subtitle_segment", "target_id": str(v.segments[0]), "content": "停用后提交"},
        )
        assert resp.status_code == 401
        assert resp.json() == {"detail": {"code": "AUTH_REQUIRED"}}
        assert resp.headers["cache-control"] == "no-store"


def test_db_unicode_whitespace_codepoints_match_python_isspace_exactly():
    """确保数据库 CHECK 使用的空白码位集合与 Python str.isspace() 在全 Unicode 范围内完全等价。"""
    expected = tuple(cp for cp in range(0x110000) if chr(cp).isspace())
    assert models.UNICODE_WHITESPACE_CODEPOINTS == expected
