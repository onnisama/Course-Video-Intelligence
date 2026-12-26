"""#17、#18 章节修订、批量确认、提交审核、教师发布与审核读稿测试。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from app import auth_routes, content_review, courses, models, videos
from app.main import create_app
from tests.support import add_course, add_member, add_user, add_video

ORIGIN = "http://127.0.0.1:5173"


def _seed_review_fixture(
    engine,
    *,
    status: str = "pending_review",
    duration: Decimal | None = Decimal("3600"),
    content_version: int = 0,
    published_at: datetime | None = None,
    segment_count: int = 4,
    chapter_count: int = 3,
    confirmation: str = "pending",
    storage_dir: Path | None = None,
):
    teacher = add_user(engine, f"teacher-{uuid4().hex[:6]}", can_create_course=True)
    course_id = add_course(engine, teacher)
    ta = add_member(engine, course_id, courses.CourseRole.TA, teacher)
    student = add_member(engine, course_id, courses.CourseRole.STUDENT, teacher)
    outsider = add_user(engine, f"outsider-{uuid4().hex[:6]}")
    other_course_id = add_course(engine, teacher)

    video_id = add_video(engine, course_id, teacher.id, status=status)
    now = datetime(2026, 12, 24, 5, 0, 0, tzinfo=UTC)
    auth_id = uuid4()
    task_id = uuid4()

    if storage_dir is not None:
        media_path = storage_dir / str(course_id) / f"{video_id}.mp4"
        media_path.parent.mkdir(parents=True, exist_ok=True)
        media_path.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"0123456789abcdef" * 8)

    segments: list[UUID] = []
    chapters: list[UUID] = []

    with engine.begin() as connection:
        connection.execute(
            models.videos.update()
            .where(models.videos.c.video_id == video_id)
            .values(
                title="第 3 讲 偏微分方程",
                duration_seconds=duration,
                content_version=content_version,
                published_at=published_at,
            )
        )
        connection.execute(
            models.external_processing_authorizations.insert().values(
                authorization_id=auth_id,
                video_id=video_id,
                confirmed_by=teacher.id,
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
                finished_at=now + timedelta(minutes=2),
            )
        )
        for index in range(1, segment_count + 1):
            seg_id = uuid4()
            segments.append(seg_id)
            connection.execute(
                models.subtitle_segments.insert().values(
                    segment_id=seg_id,
                    video_id=video_id,
                    generation_task_id=task_id,
                    sequence_no=index,
                    text=f"字幕片段 {index}",
                    start_seconds=Decimal((index - 1) * 100),
                    end_seconds=Decimal(index * 100),
                    confirmation=confirmation,
                    version=1,
                    updated_at=now + timedelta(minutes=2),
                )
            )
        for index in range(1, chapter_count + 1):
            chap_id = uuid4()
            chapters.append(chap_id)
            connection.execute(
                models.chapters.insert().values(
                    chapter_id=chap_id,
                    video_id=video_id,
                    generation_task_id=task_id,
                    sequence_no=index,
                    title=f"第 {index} 章 原标题",
                    summary=f"第 {index} 章 初始摘要内容。",
                    start_seconds=Decimal((index - 1) * 600),
                    end_seconds=Decimal(index * 600),
                    confirmation=confirmation,
                    version=1,
                    updated_at=now + timedelta(minutes=2),
                )
            )

    base = f"/api/courses/{course_id}/videos/{video_id}"
    return SimpleNamespace(
        engine=engine,
        teacher=teacher,
        ta=ta,
        student=student,
        outsider=outsider,
        actor=ta,
        course_id=course_id,
        other_course_id=other_course_id,
        video_id=video_id,
        auth_id=auth_id,
        task_id=task_id,
        segments=segments,
        chapters=chapters,
        review_url=f"{base}/review",
        chapter_url=lambda cid: f"{base}/chapters/{cid}",
        confirm_url=f"{base}/review/confirmations",
        submit_url=f"{base}/review/submissions",
        publish_url=f"{base}/publication",
        playback_url=f"{base}/playback",
        published_list_url=f"/api/courses/{course_id}/published-videos",
    )


@pytest.fixture
def env(engine, tmp_path, monkeypatch):
    storage_dir = tmp_path / "media"
    storage_dir.mkdir()
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(storage_dir))
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    ctx = _seed_review_fixture(engine, storage_dir=storage_dir)
    monkeypatch.setattr(
        auth_routes,
        "require_authenticated_session",
        lambda _token: auth_routes.AuthenticatedSession(ctx.actor, engine),
    )
    with TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        ctx.client = client
        ctx.storage_dir = storage_dir
        yield ctx


def _read_table(engine, table: sa.Table) -> list[dict]:
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(sa.select(table)).mappings().all()]


def _snapshot(engine) -> dict[str, list[dict]]:
    return {
        name: _read_table(engine, getattr(models, name))
        for name in ("videos", "subtitle_segments", "chapters", "review_submissions", "revision_logs")
    }


def test_d01_chapter_edit_confirm_submit_and_publish_flow(env):
    c = env
    # 1. 助教读审核稿
    review = c.client.get(c.review_url)
    assert review.status_code == 200
    assert review.headers["cache-control"] == "no-store"
    body = review.json()
    assert body["video"] == {
        "video_id": str(c.video_id),
        "title": "第 3 讲 偏微分方程",
        "duration_seconds": 3600.0,
        "video_status": "pending_review",
        "content_version": 0,
        "published_at": None,
    }
    assert body["generation"]["attempt_no"] == 1
    assert body["generation"]["progress"] == "succeeded"
    assert body["unconfirmed"] == {"subtitle_segment": 4, "chapter": 3}
    assert body["subtitle_segments"]["total"] == 4
    assert body["chapters"]["total"] == 3
    assert body["last_submission"] is None
    assert body["revisions"] == []

    # 2. 助教修订章节 2（标题 + 摘要 + 时间）
    ch2 = c.chapters[1]
    edited = c.client.patch(
        c.chapter_url(ch2),
        json={
            "expected_version": 1,
            "title": "  偏微分方程数值解\u3000",
            "summary": "介绍有限差分法离散化步骤与稳定性条件。",
            "start_seconds": 610,
            "end_seconds": 1190.5,
        },
    )
    assert edited.status_code == 200
    assert edited.headers["cache-control"] == "no-store"
    saved = edited.json()
    assert saved["chapter"]["chapter_id"] == str(ch2)
    assert saved["chapter"]["sequence_no"] == 2
    assert saved["chapter"]["title"] == "偏微分方程数值解"
    assert saved["chapter"]["summary"] == "介绍有限差分法离散化步骤与稳定性条件。"
    assert saved["chapter"]["start_seconds"] == 610.0
    assert saved["chapter"]["end_seconds"] == 1190.5
    assert saved["chapter"]["version"] == 2
    assert saved["chapter"]["confirmation"] == "pending"
    assert saved["video_status"] == "pending_review"
    assert saved["content_version"] == 1
    assert saved["access_suspended"] is False
    assert saved["unconfirmed"] == {"subtitle_segment": 4, "chapter": 3}

    # 校验 A1 差量留痕（未重复写入 chapter_id/sequence_no/updated_at，原为 pending 故不写 confirmation）
    logs = _read_table(c.engine, models.revision_logs)
    assert len(logs) == 1
    assert logs[0]["action"] == "edit"
    assert logs[0]["chapter_id"] == ch2
    assert logs[0]["video_id"] is None and logs[0]["segment_id"] is None
    assert logs[0]["operator_id"] == c.ta.id
    assert set(logs[0]["old_value"]) == {"title", "summary", "start_seconds", "end_seconds", "version"}
    assert set(logs[0]["new_value"]) == set(logs[0]["old_value"])
    assert logs[0]["old_value"]["title"] == "第 2 章 原标题"
    assert logs[0]["new_value"]["title"] == "偏微分方程数值解"
    assert logs[0]["old_value"]["version"] == 1 and logs[0]["new_value"]["version"] == 2

    # 3. 仅修改章节 1 的标题时，不冗余记录未改动的长摘要与时间
    ch1 = c.chapters[0]
    long_summary = "摘要" * 600
    with c.engine.begin() as conn:
        conn.execute(models.chapters.update().where(models.chapters.c.chapter_id == ch1).values(summary=long_summary))
    title_only = c.client.patch(c.chapter_url(ch1), json={"expected_version": 1, "title": "第一章 导论"})
    assert title_only.status_code == 200
    ch1_log = [row for row in _read_table(c.engine, models.revision_logs) if row["chapter_id"] == ch1][0]
    assert ch1_log["old_value"] == {"title": "第 1 章 原标题", "version": 1}
    assert ch1_log["new_value"] == {"title": "第一章 导论", "version": 2}

    # 4. 勾选确认 2 个章节（ch1 v2、ch2 v2）
    conf_two = c.client.post(
        c.confirm_url,
        json={
            "target_type": "chapter",
            "targets": [
                {"id": str(ch2), "expected_version": 2},
                {"id": str(ch1), "expected_version": 2},
            ],
        },
    )
    assert conf_two.status_code == 200
    assert conf_two.json() == {"confirmed_count": 2, "unconfirmed": {"subtitle_segment": 4, "chapter": 1}}

    # 重复勾选 1 条已确认 + 1 条待确认，只计数 1 条
    ch3 = c.chapters[2]
    conf_mix = c.client.post(
        c.confirm_url,
        json={
            "target_type": "chapter",
            "targets": [
                {"id": str(ch1), "expected_version": 2},
                {"id": str(ch3), "expected_version": 1},
            ],
        },
    )
    assert conf_mix.status_code == 200
    assert conf_mix.json() == {"confirmed_count": 1, "unconfirmed": {"subtitle_segment": 4, "chapter": 0}}

    # 5. 助教在尚有未确认字幕时提交审核仍允许，返回 201 且视频保持 pending_review；重复提交时 last_submission 取最新一条
    first_sub = c.client.post(c.submit_url)
    assert first_sub.status_code == 201
    assert first_sub.headers["cache-control"] == "no-store"
    with c.engine.begin() as conn:
        conn.execute(
            models.review_submissions.update()
            .where(models.review_submissions.c.submission_id == UUID(first_sub.json()["submission_id"]))
            .values(submitted_at=datetime(2026, 12, 24, 5, 59, 0, tzinfo=UTC))
        )
    submitted = c.client.post(c.submit_url)
    assert submitted.status_code == 201
    sub_body = submitted.json()
    assert sub_body["submission_id"] != first_sub.json()["submission_id"]
    assert sub_body["video_id"] == str(c.video_id)
    assert sub_body["submitted_by"] == str(c.ta.id)
    assert sub_body["unconfirmed"] == {"subtitle_segment": 4, "chapter": 0}

    # 6. 勾选确认 1 条字幕后再全部确认剩余字幕（content_version 当前为 2）
    conf_one_seg = c.client.post(
        c.confirm_url,
        json={"target_type": "subtitle_segment", "targets": [{"id": str(c.segments[0]), "expected_version": 1}]},
    )
    assert conf_one_seg.status_code == 200
    assert conf_one_seg.json() == {"confirmed_count": 1, "unconfirmed": {"subtitle_segment": 3, "chapter": 0}}
    seg_confirm_logs = [row for row in _read_table(c.engine, models.revision_logs) if row["segment_id"] == c.segments[0]]
    assert len(seg_confirm_logs) == 1
    assert seg_confirm_logs[0]["action"] == "confirm"
    assert seg_confirm_logs[0]["old_value"] == {"confirmation": "pending"}
    assert seg_confirm_logs[0]["new_value"] == {"confirmation": "confirmed"}

    conf_all_seg = c.client.post(
        c.confirm_url,
        json={"target_type": "subtitle_segment", "confirm_all": True, "expected_content_version": 2},
    )
    assert conf_all_seg.status_code == 200
    assert conf_all_seg.json() == {"confirmed_count": 3, "unconfirmed": {"subtitle_segment": 0, "chapter": 0}}
    video_confirm_logs = [
        row for row in _read_table(c.engine, models.revision_logs)
        if row["video_id"] == c.video_id and row["action"] == "confirm"
    ]
    assert len(video_confirm_logs) == 1
    assert video_confirm_logs[0]["old_value"] == {"target_type": "subtitle_segment", "unconfirmed": 3}
    assert video_confirm_logs[0]["new_value"] == {
        "target_type": "subtitle_segment", "unconfirmed": 0, "confirmed_count": 3,
    }

    # 再次全部确认字幕不产生新计数也不写冗余日志
    log_count_before = len(_read_table(c.engine, models.revision_logs))
    conf_all_again = c.client.post(
        c.confirm_url,
        json={"target_type": "subtitle_segment", "confirm_all": True, "expected_content_version": 2},
    )
    assert conf_all_again.status_code == 200
    assert conf_all_again.json() == {"confirmed_count": 0, "unconfirmed": {"subtitle_segment": 0, "chapter": 0}}
    assert len(_read_table(c.engine, models.revision_logs)) == log_count_before

    # 确认操作不改变章节版本号与视频 content_version
    assert _read_table(c.engine, models.videos)[0]["content_version"] == 2

    # 7. 教师发布（无请求体）
    c.actor = c.teacher
    pub = c.client.post(c.publish_url)
    assert pub.status_code == 200
    assert pub.headers["cache-control"] == "no-store"
    pub_body = pub.json()
    assert pub_body["video_id"] == str(c.video_id)
    assert pub_body["video_status"] == "published"
    assert pub_body["published_at"] is not None

    # 幂等复调发布沿用原 published_at 且不重复记日志
    logs_after_pub = _read_table(c.engine, models.revision_logs)
    pub_again = c.client.post(c.publish_url)
    assert pub_again.status_code == 200
    assert pub_again.json() == pub_body
    assert len(_read_table(c.engine, models.revision_logs)) == len(logs_after_pub)

    # 8. 审核稿包含最近提交与完整操作留痕
    after_review = c.client.get(c.review_url).json()
    assert after_review["video"]["video_status"] == "published"
    assert after_review["last_submission"]["submission_id"] == sub_body["submission_id"]
    actions = [item["action"] for item in after_review["revisions"]]
    assert "publish" in actions and "confirm" in actions and "edit" in actions
    assert all(item["operator"] in {c.teacher.username, c.ta.username} for item in after_review["revisions"])

    # 9. 学生现可查看并播放该已发布视频
    c.actor = c.student
    pub_list = c.client.get(c.published_list_url)
    assert pub_list.status_code == 200
    assert [item["video_id"] for item in pub_list.json()["items"]] == [str(c.video_id)]
    assert c.client.get(c.playback_url).status_code == 200


def test_d02_unconfirmed_items_block_publish_with_exact_counts(env):
    c = env
    # 先确认 2 条字幕与 2 个章节，剩余 2 条字幕、1 个章节未确认
    c.client.post(
        c.confirm_url,
        json={
            "target_type": "subtitle_segment",
            "targets": [{"id": str(sid), "expected_version": 1} for sid in c.segments[:2]],
        },
    )
    c.client.post(
        c.confirm_url,
        json={
            "target_type": "chapter",
            "targets": [{"id": str(cid), "expected_version": 1} for cid in c.chapters[:2]],
        },
    )

    c.actor = c.teacher
    first_try = c.client.post(c.publish_url)
    assert first_try.status_code == 409
    assert first_try.json() == {
        "detail": {"code": "CONTENT_NOT_CONFIRMED", "unconfirmed": {"subtitle_segment": 2, "chapter": 1}},
    }
    video_row = _read_table(c.engine, models.videos)[0]
    assert video_row["video_status"] == "pending_review" and video_row["published_at"] is None

    # 确认剩余 1 个章节后再次尝试发布
    c.client.post(
        c.confirm_url,
        json={"target_type": "chapter", "targets": [{"id": str(c.chapters[2]), "expected_version": 1}]},
    )
    second_try = c.client.post(c.publish_url)
    assert second_try.status_code == 409
    assert second_try.json() == {
        "detail": {"code": "CONTENT_NOT_CONFIRMED", "unconfirmed": {"subtitle_segment": 2, "chapter": 0}},
    }

    # 确认剩余 2 条字幕后发布成功
    c.client.post(
        c.confirm_url,
        json={"target_type": "subtitle_segment", "confirm_all": True, "expected_content_version": 0},
    )
    third_try = c.client.post(c.publish_url)
    assert third_try.status_code == 200
    assert third_try.json()["video_status"] == "published"


def test_d03_published_edit_suspends_student_access_and_republish_restores(env):
    c = env
    # 全部确认并首次发布
    c.client.post(
        c.confirm_url,
        json={"target_type": "subtitle_segment", "confirm_all": True, "expected_content_version": 0},
    )
    c.client.post(
        c.confirm_url,
        json={"target_type": "chapter", "confirm_all": True, "expected_content_version": 0},
    )
    c.actor = c.teacher
    first_pub = c.client.post(c.publish_url).json()
    first_published_at = _read_table(c.engine, models.videos)[0]["published_at"]

    # 学生可列表并分段播放
    c.actor = c.student
    assert len(c.client.get(c.published_list_url).json()["items"]) == 1
    assert c.client.get(c.playback_url, headers={"Range": "bytes=0-31"}).status_code == 206

    # 助教修订已发布章节 2 的结束时间（起点不变，仅终点变化）
    c.actor = c.ta
    ch2 = c.chapters[1]
    res = c.client.patch(
        c.chapter_url(ch2),
        json={
            "expected_version": 1,
            "start_seconds": 600,
            "end_seconds": 1250.5,
            "acknowledge_access_suspension": True,
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["access_suspended"] is True
    assert body["video_status"] == "pending_review"
    assert body["chapter"]["chapter_id"] == str(ch2)
    assert body["chapter"]["version"] == 2
    assert body["chapter"]["confirmation"] == "pending"
    assert body["unconfirmed"] == {"subtitle_segment": 0, "chapter": 1}

    # 重审期间保留上次 published_at，且 A1 差量同时记录 end_seconds、version 与 confirmation 重置
    video_row = _read_table(c.engine, models.videos)[0]
    assert video_row["video_status"] == "pending_review"
    assert video_row["published_at"] == first_published_at
    edit_logs = [row for row in _read_table(c.engine, models.revision_logs) if row["action"] == "edit"]
    assert len(edit_logs) == 1
    assert edit_logs[0]["old_value"] == {"end_seconds": 1200.0, "version": 1, "confirmation": "confirmed"}
    assert edit_logs[0]["new_value"] == {"end_seconds": 1250.5, "version": 2, "confirmation": "pending"}

    # 重审期间学生列表返回空且直达播放（含 Range）返回 404
    c.actor = c.student
    assert c.client.get(c.published_list_url).json() == {"items": []}
    assert videos.list_published_videos(c.engine, c.course_id) == []
    assert c.client.get(c.playback_url).status_code == 404
    assert c.client.get(c.playback_url, headers={"Range": "bytes=0-31"}).status_code == 404

    # 助教仍可读取审核稿，重新确认后教师再次发布恢复访问
    c.actor = c.ta
    assert c.client.get(c.review_url).status_code == 200
    c.client.post(c.confirm_url, json={"target_type": "chapter", "targets": [{"id": str(ch2), "expected_version": 2}]})

    c.actor = c.teacher
    repub = c.client.post(c.publish_url)
    assert repub.status_code == 200
    assert repub.json()["published_at"] >= first_pub["published_at"]
    pub_logs = [row for row in _read_table(c.engine, models.revision_logs) if row["action"] == "publish"]
    assert len(pub_logs) == 2
    assert pub_logs[-1]["old_value"]["published_at"] is not None

    c.actor = c.student
    assert [item["video_id"] for item in c.client.get(c.published_list_url).json()["items"]] == [str(c.video_id)]
    assert c.client.get(c.playback_url, headers={"Range": "bytes=0-31"}).status_code == 206


@pytest.mark.parametrize(
    "payload",
    [
        {"expected_version": 1},
        {"expected_version": 0, "title": "合法"},
        {"expected_version": True, "title": "合法"},
        {"expected_version": 1, "title": ""},
        {"expected_version": 1, "title": " \t\n\u3000\u00a0 "},
        {"expected_version": 1, "title": "标" * 201},
        {"expected_version": 1, "title": "含\x00空字符"},
        {"expected_version": 1, "title": None},
        {"expected_version": 1, "summary": ""},
        {"expected_version": 1, "summary": " \u3000 "},
        {"expected_version": 1, "summary": "摘" * 2001},
        {"expected_version": 1, "summary": "含\x00空字符"},
        {"expected_version": 1, "summary": None},
        {"expected_version": 1, "start_seconds": 10},
        {"expected_version": 1, "end_seconds": 20},
        {"expected_version": 1, "start_seconds": None, "end_seconds": None},
        {"expected_version": 1, "start_seconds": -1, "end_seconds": 20},
        {"expected_version": 1, "start_seconds": 20, "end_seconds": 20},
        {"expected_version": 1, "start_seconds": 30, "end_seconds": 20},
        {"expected_version": 1, "start_seconds": True, "end_seconds": 20},
        {"expected_version": 1, "start_seconds": "NaN", "end_seconds": 20},
        {"expected_version": 1, "title": "合法", "acknowledge_access_suspension": 1},
        {"expected_version": 1, "title": "合法", "extra_field": "x"},
    ],
)
def test_d04_chapter_edit_invalid_inputs_return_422_without_mutation(env, payload):
    before = _snapshot(env.engine)
    resp = env.client.patch(env.chapter_url(env.chapters[0]), json=payload)
    assert resp.status_code == 422
    assert resp.json() == {"detail": {"code": "INVALID_REQUEST"}}
    assert resp.headers["cache-control"] == "no-store"
    assert _snapshot(env.engine) == before


def test_d04_seven_step_precedence_and_conflict_on_published_video(env):
    c = env
    # 置为已发布状态，章节 1 版本设为 2
    now = datetime(2026, 12, 24, 6, 0, 0, tzinfo=UTC)
    with c.engine.begin() as conn:
        conn.execute(
            models.videos.update()
            .where(models.videos.c.video_id == c.video_id)
            .values(video_status="published", published_at=now, content_version=5)
        )
        conn.execute(models.subtitle_segments.update().values(confirmation="confirmed"))
        conn.execute(models.chapters.update().values(confirmation="confirmed", version=2))
    before = _snapshot(c.engine)
    ch1 = c.chapters[0]

    # Step 3 before Step 5: 不存在的章节即使未带 acknowledge_access_suspension，也应直接返 404 CHAPTER_NOT_FOUND
    missing_ch = c.client.patch(c.chapter_url(uuid4()), json={"expected_version": 1, "title": "新标题"})
    assert missing_ch.status_code == 404
    assert missing_ch.json() == {"detail": {"code": "CHAPTER_NOT_FOUND"}}

    # Step 4 before Step 5/6: 时间越界即使未同意暂停访问且版本过期，也直接返 422 并附视频时长
    over_dur = c.client.patch(
        c.chapter_url(ch1),
        json={"expected_version": 1, "start_seconds": 100, "end_seconds": 3600.5},
    )
    assert over_dur.status_code == 422
    assert over_dur.json() == {"detail": {"code": "INVALID_REQUEST", "video_duration_seconds": 3600.0}}

    # Step 5 before Step 6: 已发布未同意暂停访问（即使版本过期）返 409 ACCESS_SUSPENSION_NOT_ACKNOWLEDGED
    no_ack = c.client.patch(c.chapter_url(ch1), json={"expected_version": 1, "title": "新标题"})
    assert no_ack.status_code == 409
    assert no_ack.json() == {"detail": {"code": "ACCESS_SUSPENSION_NOT_ACKNOWLEDGED"}}

    # Step 6 before Step 7: 版本过期且提交值恰好等于库中当前值时，返 409 CONTENT_CONFLICT 而非 422
    stale_same = c.client.patch(
        c.chapter_url(ch1),
        json={"expected_version": 1, "title": "第 1 章 原标题", "acknowledge_access_suspension": True},
    )
    assert stale_same.status_code == 409
    assert stale_same.json()["detail"]["code"] == "CONTENT_CONFLICT"
    assert stale_same.json()["detail"]["current"]["version"] == 2
    assert stale_same.json()["detail"]["current"]["title"] == "第 1 章 原标题"

    # Step 7: 版本一致但值未变化（无改动）返 422 INVALID_REQUEST
    noop = c.client.patch(
        c.chapter_url(ch1),
        json={"expected_version": 2, "title": "  第 1 章 原标题 ", "acknowledge_access_suspension": True},
    )
    assert noop.status_code == 422
    assert noop.json() == {"detail": {"code": "INVALID_REQUEST"}}

    # 上述全部异常均未改动原数据与发布状态
    assert _snapshot(c.engine) == before


@pytest.mark.parametrize(
    "payload",
    [
        {"target_type": "chapter"},
        {"target_type": "chapter", "targets": []},
        {"target_type": "chapter", "targets": [{"id": str(uuid4()), "expected_version": 1}] * 201},
        {"target_type": "chapter", "confirm_all": False, "expected_content_version": 0},
        {"target_type": "chapter", "confirm_all": 1, "expected_content_version": 0},
        {"target_type": "chapter", "confirm_all": True},
        {"target_type": "chapter", "confirm_all": True, "expected_content_version": -1},
        {"target_type": "chapter", "confirm_all": True, "expected_content_version": False},
        {"target_type": "chapter", "targets": [{"id": str(uuid4()), "expected_version": 1}], "confirm_all": True, "expected_content_version": 0},
        {"target_type": "chapter", "targets": [{"id": str(uuid4()), "expected_version": True}]},
        {"target_type": "video", "confirm_all": True, "expected_content_version": 0},
        {"target_type": "chapter", "confirm_all": True, "expected_content_version": 0, "extra": 1},
    ],
)
def test_d04_confirmations_invalid_payloads_return_422(env, payload):
    before = _snapshot(env.engine)
    resp = env.client.post(env.confirm_url, json=payload)
    assert resp.status_code == 422
    assert resp.json() == {"detail": {"code": "INVALID_REQUEST"}}
    assert _snapshot(env.engine) == before


def test_d04_confirmations_duplicate_ids_missing_target_and_conflicts_rollback(env):
    c = env
    ch1, ch2 = c.chapters[0], c.chapters[1]

    # 重复 ID 返回 422
    dup = c.client.post(
        c.confirm_url,
        json={
            "target_type": "chapter",
            "targets": [
                {"id": str(ch1), "expected_version": 1},
                {"id": str(ch1), "expected_version": 1},
            ],
        },
    )
    assert dup.status_code == 422
    assert dup.json() == {"detail": {"code": "INVALID_REQUEST"}}

    # 混入不存在或他视频章节 ID：整批回滚返回 404 TARGET_NOT_FOUND
    other_video = _seed_review_fixture(c.engine, storage_dir=c.storage_dir)
    before = _snapshot(c.engine)
    cross_target = c.client.post(
        c.confirm_url,
        json={
            "target_type": "chapter",
            "targets": [
                {"id": str(ch1), "expected_version": 1},
                {"id": str(other_video.chapters[0]), "expected_version": 1},
            ],
        },
    )
    assert cross_target.status_code == 404
    assert cross_target.json() == {"detail": {"code": "TARGET_NOT_FOUND"}}
    assert _snapshot(c.engine) == before

    # ch2 编辑升级至版本 2 后，勾选 ch1(v1)+ch2(v1) 整批回滚返回冲突明细；confirm_all 旧版本返回 current_content_version
    c.client.patch(c.chapter_url(ch2), json={"expected_version": 1, "title": "已改章节 2"})
    before_conflict = _snapshot(c.engine)
    target_conflict = c.client.post(
        c.confirm_url,
        json={
            "target_type": "chapter",
            "targets": [
                {"id": str(ch1), "expected_version": 1},
                {"id": str(ch2), "expected_version": 1},
            ],
        },
    )
    assert target_conflict.status_code == 409
    assert target_conflict.json() == {
        "detail": {"code": "CONTENT_CONFLICT", "conflicts": [{"id": str(ch2), "current_version": 2}]},
    }
    assert _snapshot(c.engine) == before_conflict

    all_conflict = c.client.post(
        c.confirm_url,
        json={"target_type": "chapter", "confirm_all": True, "expected_content_version": 0},
    )
    assert all_conflict.status_code == 409
    assert all_conflict.json() == {"detail": {"code": "CONTENT_CONFLICT", "current_content_version": 1}}
    assert _snapshot(c.engine) == before_conflict


def test_d04_revision_log_failure_rolls_back_edit_confirm_and_publish(env):
    c = env
    # 1. 编辑回滚（已发布视频仍维持 published）
    with c.engine.begin() as conn:
        conn.execute(
            models.videos.update()
            .where(models.videos.c.video_id == c.video_id)
            .values(video_status="published", published_at=datetime(2026, 12, 24, 6, 0, 0, tzinfo=UTC))
        )
        conn.execute(models.subtitle_segments.update().values(confirmation="confirmed"))
        conn.execute(models.chapters.update().values(confirmation="confirmed"))
        conn.exec_driver_sql(
            "CREATE TRIGGER stop_revision_log BEFORE INSERT ON revision_logs "
            "BEGIN SELECT RAISE(ABORT, 'simulated failure'); END"
        )
    before_edit = _snapshot(c.engine)
    resp = c.client.patch(
        c.chapter_url(c.chapters[0]),
        json={"expected_version": 1, "title": "触发回滚", "acknowledge_access_suspension": True},
    )
    assert resp.status_code == 503
    assert resp.json() == {"detail": {"code": "VIDEO_SERVICE_UNAVAILABLE"}}
    assert _snapshot(c.engine) == before_edit

    # 2. 确认与发布回滚
    with c.engine.begin() as conn:
        conn.execute(models.videos.update().where(models.videos.c.video_id == c.video_id).values(video_status="pending_review"))
        conn.execute(models.chapters.update().where(models.chapters.c.chapter_id == c.chapters[0]).values(confirmation="pending"))
    before_confirm = _snapshot(c.engine)
    conf_fail = c.client.post(
        c.confirm_url,
        json={"target_type": "chapter", "targets": [{"id": str(c.chapters[0]), "expected_version": 1}]},
    )
    assert conf_fail.status_code == 503
    assert _snapshot(c.engine) == before_confirm

    with c.engine.begin() as conn:
        conn.execute(models.chapters.update().values(confirmation="confirmed"))
    before_pub = _snapshot(c.engine)
    c.actor = c.teacher
    pub_fail = c.client.post(c.publish_url)
    assert pub_fail.status_code == 503
    assert _snapshot(c.engine) == before_pub


def test_d05_auth_origin_permissions_and_non_leaking_audit_logs(env, caplog):
    c = env
    before = _snapshot(c.engine)

    # 1. 助教无发布权：403 + 记 1 次越权日志且不含标题/摘要
    c.actor = c.ta
    with caplog.at_level("WARNING"):
        ta_pub = c.client.post(c.publish_url)
    assert ta_pub.status_code == 403
    assert ta_pub.json() == {"detail": {"code": "FORBIDDEN"}}
    assert ta_pub.headers["cache-control"] == "no-store"
    assert caplog.text.count("review_access_forbidden") == 1
    assert "原标题" not in caplog.text and "初始摘要" not in caplog.text

    # 2. 学生与非课程成员访问全部 5 个接口均被 403 拒绝且不泄露内容
    for unauthorized in (c.student, c.outsider):
        c.actor = unauthorized
        responses = [
            c.client.get(c.review_url),
            c.client.patch(c.chapter_url(c.chapters[0]), json={"expected_version": 1, "title": "越权修改"}),
            c.client.post(c.confirm_url, json={"target_type": "chapter", "confirm_all": True, "expected_content_version": 0}),
            c.client.post(c.submit_url),
            c.client.post(c.publish_url),
        ]
        for resp in responses:
            assert resp.status_code == 403
            assert resp.json() == {"detail": {"code": "FORBIDDEN"}}
            assert resp.headers["cache-control"] == "no-store"

    # 3. 跨源写请求返回 403 ORIGIN_FORBIDDEN
    c.actor = c.teacher
    bad_origin = {"Origin": "https://evil.invalid"}
    for resp in (
        c.client.patch(c.chapter_url(c.chapters[0]), headers=bad_origin, json={"expected_version": 1, "title": "跨源"}),
        c.client.post(c.confirm_url, headers=bad_origin, json={"target_type": "chapter", "confirm_all": True, "expected_content_version": 0}),
        c.client.post(c.submit_url, headers=bad_origin),
        c.client.post(c.publish_url, headers=bad_origin),
    ):
        assert resp.status_code == 403
        assert resp.json() == {"detail": {"code": "ORIGIN_FORBIDDEN"}}

    # 4. 跨课视频归属校验统一返回 404 VIDEO_NOT_FOUND
    other_base = f"/api/courses/{c.other_course_id}/videos/{c.video_id}"
    assert c.client.get(f"{other_base}/review").json() == {"detail": {"code": "VIDEO_NOT_FOUND"}}
    assert c.client.patch(f"{other_base}/chapters/{c.chapters[0]}", json={"expected_version": 1, "title": "跨课"}).status_code == 404
    assert c.client.post(f"{other_base}/publication").status_code == 404

    assert _snapshot(c.engine) == before


def test_d05_missing_session_returns_401(engine, monkeypatch):
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    base = f"/api/courses/{uuid4()}/videos/{uuid4()}"
    with TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        for resp in (
            client.get(f"{base}/review"),
            client.patch(f"{base}/chapters/{uuid4()}", json={"expected_version": 1, "title": "无会话"}),
            client.post(f"{base}/review/confirmations", json={"target_type": "chapter", "confirm_all": True, "expected_content_version": 0}),
            client.post(f"{base}/review/submissions"),
            client.post(f"{base}/publication"),
        ):
            assert resp.status_code == 401
            assert resp.json() == {"detail": {"code": "AUTH_REQUIRED"}}
            assert resp.headers["cache-control"] == "no-store"


def test_d05_state_preconditions_for_draft_missing_duration_and_published(env):
    c = env
    c.actor = c.teacher

    # 1. draft 状态下全部 5 个接口返 409 CONTENT_NOT_READY
    with c.engine.begin() as conn:
        conn.execute(models.videos.update().where(models.videos.c.video_id == c.video_id).values(video_status="draft"))
    for resp in (
        c.client.get(c.review_url),
        c.client.patch(c.chapter_url(c.chapters[0]), json={"expected_version": 1, "title": "草稿改"}),
        c.client.post(c.confirm_url, json={"target_type": "chapter", "confirm_all": True, "expected_content_version": 0}),
        c.client.post(c.submit_url),
        c.client.post(c.publish_url),
    ):
        assert resp.status_code == 409
        assert resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}

    # 2. pending_review 但 duration_seconds 缺失或为 0 时返 409 CONTENT_NOT_READY
    for bad_duration in (None, Decimal("0")):
        with c.engine.begin() as conn:
            conn.execute(
                models.videos.update()
                .where(models.videos.c.video_id == c.video_id)
                .values(video_status="pending_review", duration_seconds=bad_duration)
            )
        assert c.client.get(c.review_url).json() == {"detail": {"code": "CONTENT_NOT_READY"}}
        assert c.client.patch(c.chapter_url(c.chapters[0]), json={"expected_version": 1, "title": "无效时长"}).json() == {
            "detail": {"code": "CONTENT_NOT_READY"}
        }
        assert c.client.post(c.publish_url).json() == {"detail": {"code": "CONTENT_NOT_READY"}}

    # 3. published 状态下 confirmations 与 submissions 返 409 VIDEO_ALREADY_PUBLISHED
    with c.engine.begin() as conn:
        conn.execute(
            models.videos.update()
            .where(models.videos.c.video_id == c.video_id)
            .values(video_status="published", duration_seconds=Decimal("3600"), published_at=datetime.now(UTC))
        )
    assert c.client.post(
        c.confirm_url,
        json={"target_type": "chapter", "confirm_all": True, "expected_content_version": 0},
    ).json() == {"detail": {"code": "VIDEO_ALREADY_PUBLISHED"}}
    assert c.client.post(c.submit_url).json() == {"detail": {"code": "VIDEO_ALREADY_PUBLISHED"}}


@pytest.mark.parametrize(
    "corrupt_case",
    [
        "no_succeeded_task",
        "newer_processing_task",
        "mixed_batch_segment",
        "empty_chapters",
        "unicode_blank_segment_text",
        "nul_chapter_summary",
        "unicode_blank_chapter_title",
        "segment_beyond_duration",
        "chapter_beyond_duration",
    ],
)
def test_d05_publish_completeness_guards_reject_corrupted_batches(env, corrupt_case):
    c = env
    c.actor = c.teacher
    # 先将两类内容全部标记为 confirmed，确保仅测试完整性守卫
    with c.engine.begin() as conn:
        conn.execute(models.subtitle_segments.update().values(confirmation="confirmed"))
        conn.execute(models.chapters.update().values(confirmation="confirmed"))

        if corrupt_case == "no_succeeded_task":
            conn.execute(
                models.generation_tasks.update()
                .where(models.generation_tasks.c.task_id == c.task_id)
                .values(progress="failed", failure_reason="模拟失败")
            )
        elif corrupt_case == "newer_processing_task":
            now = datetime.now(UTC)
            conn.execute(
                models.generation_tasks.insert().values(
                    task_id=uuid4(),
                    video_id=c.video_id,
                    attempt_no=2,
                    progress="processing",
                    authorization_id=c.auth_id,
                    started_at=now,
                    finished_at=None,
                )
            )
        elif corrupt_case == "mixed_batch_segment":
            extra_task = uuid4()
            now = datetime.now(UTC)
            conn.execute(
                models.generation_tasks.insert().values(
                    task_id=extra_task,
                    video_id=c.video_id,
                    attempt_no=2,
                    progress="succeeded",
                    authorization_id=c.auth_id,
                    started_at=now,
                    finished_at=now,
                )
            )
            # 最新成功批次为 extra_task，而原批次数据残留在库中
        elif corrupt_case == "empty_chapters":
            conn.execute(models.chapters.delete().where(models.chapters.c.video_id == c.video_id))
        elif corrupt_case == "unicode_blank_segment_text":
            # SQLite 的 trim() 仅去 ASCII 空格，可存入 \u3000/\u00a0 验证应用层 Unicode 去空白校验
            conn.execute(
                models.subtitle_segments.update()
                .where(models.subtitle_segments.c.segment_id == c.segments[0])
                .values(text="\u3000\u00a0\t")
            )
        elif corrupt_case == "nul_chapter_summary":
            conn.execute(
                models.chapters.update()
                .where(models.chapters.c.chapter_id == c.chapters[0])
                .values(summary="异常\x00摘要")
            )
        elif corrupt_case == "unicode_blank_chapter_title":
            # SQLite 的 trim() 仅去 ASCII 空格，可存入 \u3000/\u00a0 验证应用层 Unicode 去空白校验
            conn.execute(
                models.chapters.update()
                .where(models.chapters.c.chapter_id == c.chapters[0])
                .values(title="\u3000\u00a0")
            )
        elif corrupt_case == "segment_beyond_duration":
            conn.execute(
                models.subtitle_segments.update()
                .where(models.subtitle_segments.c.segment_id == c.segments[0])
                .values(start_seconds=Decimal("3500"), end_seconds=Decimal("3600.1"))
            )
        elif corrupt_case == "chapter_beyond_duration":
            conn.execute(
                models.chapters.update()
                .where(models.chapters.c.chapter_id == c.chapters[0])
                .values(start_seconds=Decimal("3500"), end_seconds=Decimal("3605"))
            )

    before = _snapshot(c.engine)
    review_resp = c.client.get(c.review_url)
    assert review_resp.status_code == 409
    assert review_resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    assert review_resp.headers["cache-control"] == "no-store"

    if corrupt_case in {"no_succeeded_task", "newer_processing_task", "mixed_batch_segment", "empty_chapters"}:
        edit_resp = c.client.patch(c.chapter_url(c.chapters[0]), json={"expected_version": 1, "title": "不应修改坏批次"})
        assert edit_resp.status_code == 409
        assert edit_resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
        assert edit_resp.headers["cache-control"] == "no-store"

    target_type = (
        "subtitle_segment"
        if corrupt_case in {"unicode_blank_segment_text", "segment_beyond_duration"}
        else "chapter"
    )
    confirm_all_resp = c.client.post(
        c.confirm_url,
        json={"target_type": target_type, "confirm_all": True, "expected_content_version": 0},
    )
    assert confirm_all_resp.status_code == 409
    assert confirm_all_resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    assert confirm_all_resp.headers["cache-control"] == "no-store"

    sub_resp = c.client.post(c.submit_url)
    assert sub_resp.status_code == 409
    assert sub_resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    assert sub_resp.headers["cache-control"] == "no-store"

    resp = c.client.post(c.publish_url)
    assert resp.status_code == 409
    assert resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    assert resp.headers["cache-control"] == "no-store"
    assert _snapshot(c.engine) == before


def test_review_pagination_and_recent_20_revisions_limit(env):
    c = env
    # 分页校验：page_size=2、segment_page=2、chapter_page=2 及越界页码
    page2 = c.client.get(f"{c.review_url}?segment_page=2&chapter_page=2&page_size=2")
    assert page2.status_code == 200
    body = page2.json()
    assert body["subtitle_segments"]["page"] == 2
    assert body["subtitle_segments"]["page_size"] == 2
    assert body["subtitle_segments"]["total"] == 4
    assert [item["sequence_no"] for item in body["subtitle_segments"]["items"]] == [3, 4]
    assert [item["sequence_no"] for item in body["chapters"]["items"]] == [3]

    # 越界页码（含极大页码）安全返回空列表，不触发 SQL OFFSET 溢出
    huge_page = c.client.get(f"{c.review_url}?segment_page=99999999999999999999&chapter_page=99999999999999999999&page_size=50")
    assert huge_page.status_code == 200
    assert huge_page.headers["cache-control"] == "no-store"
    assert huge_page.json()["subtitle_segments"]["items"] == []
    assert huge_page.json()["subtitle_segments"]["total"] == 4
    assert huge_page.json()["chapters"]["items"] == []
    assert huge_page.json()["chapters"]["total"] == 3

    # 非法分页参数返 422
    for query in ("segment_page=0", "chapter_page=-1", "page_size=0", "page_size=201", "page_size=abc"):
        bad = c.client.get(f"{c.review_url}?{query}")
        assert bad.status_code == 422
        assert bad.json() == {"detail": {"code": "INVALID_REQUEST"}}

    # 写入 25 条跨视频/字幕/章节留痕，校验仅按倒序返回最近 20 条且带操作人账号名
    base_time = datetime(2026, 12, 24, 7, 0, 0, tzinfo=UTC)
    expected_ids: list[UUID] = []
    with c.engine.begin() as conn:
        for i in range(25):
            rev_id = uuid4()
            expected_ids.append(rev_id)
            row = {
                "revision_id": rev_id,
                "operator_id": c.teacher.id if i % 2 == 0 else c.ta.id,
                "old_value": {"step": i},
                "new_value": {"step": i + 1},
                "operated_at": base_time + timedelta(seconds=i),
            }
            if i % 3 == 0:
                row.update(video_id=c.video_id, action="publish")
            elif i % 3 == 1:
                row.update(segment_id=c.segments[0], action="edit")
            else:
                row.update(chapter_id=c.chapters[0], action="confirm")
            conn.execute(models.revision_logs.insert().values(**row))

    summary = c.client.get(f"{c.review_url}?segment_page=1&chapter_page=1&page_size=1")
    assert summary.status_code == 200
    revisions = summary.json()["revisions"]
    assert len(revisions) == 20
    assert [item["revision_id"] for item in revisions] == [str(rid) for rid in reversed(expected_ids[-20:])]
    assert {item["target_type"] for item in revisions} == {"video", "subtitle_segment", "chapter"}
    assert {item["operator"] for item in revisions} == {c.teacher.username, c.ta.username}


def test_0009_database_constraints_and_restrict_delete(env):
    c = env
    now = datetime.now(UTC)

    # 1. content_version 不能为负
    with pytest.raises(IntegrityError):
        with c.engine.begin() as conn:
            conn.execute(models.videos.update().where(models.videos.c.video_id == c.video_id).values(content_version=-1))

    # 2. revision_logs 目标三选一互斥与 action 匹配约束
    invalid_logs = [
        {"action": "edit"},  # 全空
        {"video_id": c.video_id, "chapter_id": c.chapters[0], "action": "confirm"},  # 两个非空
        {"video_id": c.video_id, "action": "edit"},  # edit 不能指向 video
        {"chapter_id": c.chapters[0], "action": "publish"},  # publish 不能指向 chapter
        {"video_id": c.video_id, "action": "delete"},  # 非法 action
    ]
    for bad in invalid_logs:
        with pytest.raises(IntegrityError):
            with c.engine.begin() as conn:
                conn.execute(
                    models.revision_logs.insert().values(
                        revision_id=uuid4(),
                        operator_id=c.ta.id,
                        old_value={"a": 1},
                        new_value={"a": 2},
                        operated_at=now,
                        **bad,
                    )
                )

    # 3. ON DELETE RESTRICT 阻止删除已有留痕的章节
    with c.engine.begin() as conn:
        conn.execute(
            models.revision_logs.insert().values(
                revision_id=uuid4(),
                chapter_id=c.chapters[0],
                action="edit",
                operator_id=c.ta.id,
                old_value={"title": "a"},
                new_value={"title": "b"},
                operated_at=now,
            )
        )
    with pytest.raises(IntegrityError):
        with c.engine.begin() as conn:
            conn.execute(models.chapters.delete().where(models.chapters.c.chapter_id == c.chapters[0]))


def test_negative_zero_normalized_and_stored_text_length_guard(env):
    c = env
    ch2 = c.chapters[1]
    resp = c.client.patch(
        c.chapter_url(ch2),
        json={"expected_version": 1, "start_seconds": -0.0, "end_seconds": 1200},
    )
    assert resp.status_code == 200
    log = _read_table(c.engine, models.revision_logs)[-1]
    assert log["new_value"]["start_seconds"] == 0.0
    assert str(log["new_value"]["start_seconds"]) == "0.0"

    assert content_review._valid_stored_text("标" * 200, max_length=200) is True
    assert content_review._valid_stored_text("标" * 201, max_length=200) is False
    assert content_review._valid_stored_text("摘" * 2000, max_length=2000) is True
    assert content_review._valid_stored_text("摘" * 2001, max_length=2000) is False


def test_lone_surrogates_return_422_with_no_store(env):
    c = env
    before = _snapshot(c.engine)
    headers = {"Origin": ORIGIN, "Content-Type": "application/json"}
    for raw_body in (
        b'{"expected_version":1,"title":"bad\\ud800"}',
        b'{"expected_version":1,"summary":"bad\\udfff"}',
    ):
        resp = c.client.patch(c.chapter_url(c.chapters[0]), content=raw_body, headers=headers)
        assert resp.status_code == 422
        assert resp.json() == {"detail": {"code": "INVALID_REQUEST"}}
        assert resp.headers["cache-control"] == "no-store"
    assert _snapshot(c.engine) == before
    assert content_review._valid_stored_text("bad\ud800") is False


def test_unexpected_route_error_returns_safe_json_with_no_store(env, monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("internal-secret-token")

    monkeypatch.setattr(content_review, "get_video_review", boom)
    resp = env.client.get(env.review_url)
    assert resp.status_code == 503
    assert resp.json() == {"detail": {"code": "VIDEO_SERVICE_UNAVAILABLE"}}
    assert "internal-secret-token" not in resp.text
    assert resp.headers["cache-control"] == "no-store"


def test_numeric_extreme_bounds_and_high_precision_roundtrip(env):
    assert content_review._valid_duration(Decimal("1e1000")) is None
    assert content_review._valid_duration(Decimal("1e-1000")) is None
    assert content_review._valid_stored_range(Decimal("0"), Decimal("1e-1000"), Decimal("3600")) is False
    assert content_review._valid_stored_range(Decimal("1e-1000"), Decimal("3600"), Decimal("3600")) is False
    assert content_review._valid_stored_range(Decimal("-1e-1000"), Decimal("3600"), Decimal("3600")) is False
    assert content_review._conflict_range_floats(Decimal("-1e-1000"), Decimal("3600")) is None
    assert content_review._conflict_range_floats(Decimal("1e-1000"), Decimal("3600")) is None
    assert content_review._valid_stored_range(Decimal("0"), Decimal("1e1000"), Decimal("1e1001")) is False
    for bad_start in (Decimal("-1e-1000"), Decimal("1e-1000")):
        with pytest.raises(content_review.ReviewError) as exc:
            content_review._serialize_chapter_conflict({
                "chapter_id": uuid4(),
                "sequence_no": 1,
                "title": "t",
                "summary": "s",
                "start_seconds": bad_start,
                "end_seconds": Decimal("3600"),
                "confirmation": "pending",
                "version": 1,
                "updated_at": datetime.now(UTC),
            })
        assert exc.value.status_code == 409 and exc.value.detail == {"code": "CONTENT_NOT_READY"}

    c = env
    ch2 = c.chapters[1]
    with c.engine.begin() as conn:
        conn.execute(
            models.chapters.update()
            .where(models.chapters.c.chapter_id == ch2)
            .values(start_seconds=Decimal("600.0000000000000001"), end_seconds=Decimal("1200"))
        )

    # 提交与 GET /review 相同浮点表示的起止时间，按无实质变化返 422
    noop = c.client.patch(
        c.chapter_url(ch2),
        json={"expected_version": 1, "start_seconds": 600.0, "end_seconds": 1200.0},
    )
    assert noop.status_code == 422

    # 仅改终点时，留痕只记 end_seconds，不产生 600.0 -> 600.0 假差量
    changed = c.client.patch(
        c.chapter_url(ch2),
        json={"expected_version": 1, "start_seconds": 600.0, "end_seconds": 1250.0},
    )
    assert changed.status_code == 200
    log = _read_table(c.engine, models.revision_logs)[-1]
    assert log["old_value"] == {"end_seconds": 1200.0, "version": 1}
    assert log["new_value"] == {"end_seconds": 1250.0, "version": 2}


@pytest.mark.parametrize("target_table", ["chapter", "subtitle_segment"])
@pytest.mark.parametrize("bad_end", [Decimal("1e1000"), Decimal("3605")])
def test_get_review_and_edit_reject_corrupt_stored_ranges_without_null(env, target_table, bad_end):
    c = env
    with c.engine.begin() as conn:
        if target_table == "chapter":
            conn.execute(
                models.chapters.update()
                .where(models.chapters.c.chapter_id == c.chapters[0])
                .values(start_seconds=Decimal("0"), end_seconds=bad_end)
            )
        else:
            conn.execute(
                models.subtitle_segments.update()
                .where(models.subtitle_segments.c.segment_id == c.segments[0])
                .values(start_seconds=Decimal("0"), end_seconds=bad_end)
            )

    resp = c.client.get(c.review_url)
    assert resp.status_code == 409
    assert resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    assert resp.headers["cache-control"] == "no-store"

    if target_table == "chapter":
        edit = c.client.patch(c.chapter_url(c.chapters[0]), json={"expected_version": 1, "title": "不应带出 null"})
    else:
        seg_url = f"/api/courses/{c.course_id}/videos/{c.video_id}/subtitle-segments/{c.segments[0]}"
        edit = c.client.patch(seg_url, json={"expected_version": 1, "text": "不应带出 null"})
    assert edit.status_code == 409
    assert edit.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    assert edit.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("bad_start", "bad_end", "expected_old_end"),
    [
        (Decimal("3500"), Decimal("3605"), 3605.0),
        (Decimal("0"), Decimal("1e1000"), "Infinity"),
    ],
)
def test_patch_chapter_repairs_invalid_stored_range_and_unblocks_flow(env, bad_start, bad_end, expected_old_end):
    """旧章节时间越界或损坏时，PATCH 提供合法新范围可修复并解除后续读稿、提交与发布阻塞。"""
    c = env
    ch0 = c.chapters[0]
    with c.engine.begin() as conn:
        conn.execute(
            models.chapters.update()
            .where(models.chapters.c.chapter_id == ch0)
            .values(start_seconds=bad_start, end_seconds=bad_end)
        )

    # 越界旧值（有限浮点）遇旧版本号仍正确返回 CONTENT_CONFLICT 附 current；极端不可序列化值则返回 409 CONTENT_NOT_READY
    stale = c.client.patch(
        c.chapter_url(ch0),
        json={"expected_version": 99, "start_seconds": 3500, "end_seconds": 3600},
    )
    assert stale.status_code == 409
    if bad_end == Decimal("3605"):
        assert stale.json()["detail"]["code"] == "CONTENT_CONFLICT"
        assert stale.json()["detail"]["current"]["end_seconds"] == 3605.0
    else:
        assert stale.json() == {"detail": {"code": "CONTENT_NOT_READY"}}

    repaired = c.client.patch(
        c.chapter_url(ch0),
        json={"expected_version": 1, "start_seconds": 3500, "end_seconds": 3600},
    )
    assert repaired.status_code == 200
    assert repaired.headers["cache-control"] == "no-store"
    body = repaired.json()
    assert body["chapter"]["start_seconds"] == 3500.0
    assert body["chapter"]["end_seconds"] == 3600.0
    assert body["chapter"]["version"] == 2

    log = _read_table(c.engine, models.revision_logs)[-1]
    assert log["new_value"]["end_seconds"] == 3600.0
    assert log["new_value"]["version"] == 2
    assert log["old_value"]["version"] == 1
    if bad_end == Decimal("3605"):
        assert log["old_value"] == {"end_seconds": expected_old_end, "version": 1}
        assert log["new_value"] == {"end_seconds": 3600.0, "version": 2}
    else:
        assert isinstance(log["old_value"]["end_seconds"], str)

    # 修复后读稿、提交审核、全量确认与发布链路全部畅通
    assert c.client.get(c.review_url).status_code == 200
    assert c.client.post(c.submit_url).status_code == 201
    for target_type in ("subtitle_segment", "chapter"):
        assert (
            c.client.post(
                c.confirm_url,
                json={"target_type": target_type, "confirm_all": True, "expected_content_version": 1},
            ).status_code
            == 200
        )
    c.actor = c.teacher
    pub = c.client.post(c.publish_url)
    assert pub.status_code == 200 and pub.json()["video_status"] == "published"


def test_submit_review_rejects_mixed_batch_even_when_latest_attempt_has_partial_rows(env):
    """最新成功批次仅有部分新行且残留旧批次数据时，提交审核与发布一致返回 409 CONTENT_NOT_READY。"""
    c = env
    attempt2 = uuid4()
    now = datetime.now(UTC)
    with c.engine.begin() as conn:
        conn.execute(
            models.generation_tasks.insert().values(
                task_id=attempt2,
                video_id=c.video_id,
                attempt_no=2,
                progress="succeeded",
                authorization_id=c.auth_id,
                started_at=now,
                finished_at=now,
            )
        )
        # 仅将一条字幕迁至 attempt 2，其余字幕与章节仍属 attempt 1（混批）
        conn.execute(
            models.subtitle_segments.update()
            .where(models.subtitle_segments.c.segment_id == c.segments[0])
            .values(generation_task_id=attempt2)
        )

    before = _snapshot(c.engine)
    responses = [
        c.client.get(c.review_url),
        c.client.patch(c.chapter_url(c.chapters[0]), json={"expected_version": 1, "title": "混批禁止修订"}),
        c.client.post(
            c.confirm_url,
            json={"target_type": "chapter", "targets": [{"id": str(c.chapters[0]), "expected_version": 1}]},
        ),
        c.client.post(
            c.confirm_url,
            json={"target_type": "chapter", "confirm_all": True, "expected_content_version": 0},
        ),
        c.client.post(c.submit_url),
    ]
    c.actor = c.teacher
    responses.append(c.client.post(c.publish_url))
    for resp in responses:
        assert resp.status_code == 409
        assert resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
        assert resp.headers["cache-control"] == "no-store"
    assert _snapshot(c.engine) == before


def test_corrupted_chapter_text_and_targets_confirmation_boundaries(env):
    """损坏章节文本禁止未修复写回或被确认，但允许合法 PATCH 修复及独立确认其他正常条目。"""
    c = env
    ch0, ch1 = c.chapters[0], c.chapters[1]
    with c.engine.begin() as conn:
        conn.execute(
            models.chapters.update()
            .where(models.chapters.c.chapter_id == ch0)
            .values(title="\u3000\u00a0")
        )

    before = _snapshot(c.engine)
    # 1) 仅改摘要不修坏标题 -> 409 CONTENT_NOT_READY
    partial_edit = c.client.patch(c.chapter_url(ch0), json={"expected_version": 1, "summary": "仅改摘要"})
    assert partial_edit.status_code == 409
    assert partial_edit.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    # 2) 勾选确认损坏章节或全量确认章节 -> 409 CONTENT_NOT_READY
    conf_bad = c.client.post(
        c.confirm_url,
        json={"target_type": "chapter", "targets": [{"id": str(ch0), "expected_version": 1}]},
    )
    assert conf_bad.status_code == 409
    assert conf_bad.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    conf_all_bad = c.client.post(
        c.confirm_url,
        json={"target_type": "chapter", "confirm_all": True, "expected_content_version": 0},
    )
    assert conf_all_bad.status_code == 409
    assert conf_all_bad.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
    assert _snapshot(c.engine) == before

    # 3) 独立确认正常的 ch1 仍允许
    conf_good = c.client.post(
        c.confirm_url,
        json={"target_type": "chapter", "targets": [{"id": str(ch1), "expected_version": 1}]},
    )
    assert conf_good.status_code == 200
    assert conf_good.json() == {"confirmed_count": 1, "unconfirmed": {"subtitle_segment": 4, "chapter": 2}}

    # 4) 旧版本编辑带有效 UTF-8 空白旧标题仍返 CONTENT_CONFLICT 附 current；正确版本修复标题后链路畅通
    stale = c.client.patch(c.chapter_url(ch0), json={"expected_version": 99, "title": "修复标题"})
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "CONTENT_CONFLICT"
    repaired = c.client.patch(c.chapter_url(ch0), json={"expected_version": 1, "title": "修复标题"})
    assert repaired.status_code == 200
    assert repaired.json()["chapter"]["title"] == "修复标题"
    assert c.client.get(c.review_url).status_code == 200
    assert c.client.post(c.submit_url).status_code == 201

    # 5) 超过默认 28 位精度的极端 Decimal 留痕不发生静默舍入
    exact_big = Decimal("1" + "0" * 999 + "1")
    assert content_review._stored_time_for_log(exact_big) == str(exact_big)
    assert content_review._stored_time_for_log(Decimal("1" + "0" * 1000)) == "1E+1000"
    assert content_review._stored_time_for_log(Decimal("1e-1000")) == "1E-1000"


def test_batch_confirm_revisions_have_deterministic_monotonic_timestamps(env):
    c = env
    resp = c.client.post(
        c.confirm_url,
        json={
            "target_type": "chapter",
            "targets": [{"id": str(cid), "expected_version": 1} for cid in c.chapters],
        },
    )
    after_confirm = datetime.now(UTC)
    assert resp.status_code == 200
    logs = sorted(
        [row for row in _read_table(c.engine, models.revision_logs) if row["action"] == "confirm"],
        key=lambda row: row["operated_at"],
    )
    assert len(logs) == 3
    assert logs[0]["operated_at"] < logs[1]["operated_at"] < logs[2]["operated_at"]
    last_ts = logs[-1]["operated_at"]
    last_utc = last_ts.replace(tzinfo=UTC) if last_ts.tzinfo is None else last_ts.astimezone(UTC)
    assert last_utc <= after_confirm


def test_runtime_openapi_matches_static_review_contract():
    from openapi_spec_validator.readers import read_from_filename

    runtime = create_app().openapi()
    operation_ids = {
        op.get("operationId")
        for path_item in runtime["paths"].values()
        for op in path_item.values()
        if isinstance(op, dict)
    }
    assert {
        "getCourseVideoReview",
        "editCourseVideoChapter",
        "confirmCourseVideoReview",
        "submitCourseVideoReview",
        "publishCourseVideo",
    }.issubset(operation_ids)

    schemas = runtime["components"]["schemas"]
    assert "video_status" in schemas["ChapterSavedResponse"]["required"]
    assert "video_status" in schemas["VideoPublicationResponse"]["required"]

    static_path = Path(__file__).resolve().parents[2] / "docs" / "design" / "openapi.yaml"
    static_spec, _ = read_from_filename(str(static_path))
    static_codes = set(
        static_spec["components"]["schemas"]["ReviewError"]["properties"]["detail"]["properties"]["code"]["enum"]
    )
    runtime_codes = set(schemas["ReviewErrorDetail"]["properties"]["code"]["enum"])
    assert runtime_codes == static_codes


def test_subtitle_edit_integrates_with_0009_review_confirm_and_publish(env):
    """跨模块联动：PR #96 字幕校对直接落入真实 0009 表，并与读稿、确认、发布闭环一致。"""
    c = env
    c.actor = c.ta
    seg_url = f"/api/courses/{c.course_id}/videos/{c.video_id}/subtitle-segments/{c.segments[0]}"
    edited = c.client.patch(seg_url, json={"expected_version": 1, "text": "字幕校对与 0009 联调"})
    assert edited.status_code == 200
    body = edited.json()
    assert body["segment"]["text"] == "字幕校对与 0009 联调"
    assert body["segment"]["version"] == 2
    assert body["content_version"] == 1

    review = c.client.get(c.review_url)
    assert review.status_code == 200
    rev_data = review.json()
    assert rev_data["video"]["content_version"] == 1
    assert rev_data["subtitle_segments"]["items"][0]["text"] == "字幕校对与 0009 联调"
    assert rev_data["revisions"][0]["action"] == "edit"
    assert rev_data["revisions"][0]["target_type"] == "subtitle_segment"
    assert rev_data["revisions"][0]["target_id"] == str(c.segments[0])

    # 确认全部字幕与章节后由教师发布，验证两类接口共用同一套 0009 状态机与留痕表
    c.actor = c.teacher
    for target_type in ("subtitle_segment", "chapter"):
        conf = c.client.post(
            c.confirm_url,
            json={"target_type": target_type, "confirm_all": True, "expected_content_version": 1},
        )
        assert conf.status_code == 200
    pub = c.client.post(c.publish_url)
    assert pub.status_code == 200 and pub.json()["video_status"] == "published"
