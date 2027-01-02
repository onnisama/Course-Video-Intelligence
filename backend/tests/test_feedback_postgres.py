"""真实 PostgreSQL 环境下的 0011 迁移、约束、快照隔离与错误反馈并发回归测试（#19）。

仅在显式设置 TEST_POSTGRES_URL 时运行，每个用例在独立临时 Schema 内建表/迁移并在结束后
级联清理，绝不读取仓库 .env 或修改共享数据库。
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import os
from pathlib import Path
from threading import Barrier, Event, get_ident
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from app import auth_routes, content_review, courses, error_feedback, models, subtitle_review
from app.main import create_app
from tests.support import add_course, add_member, add_user, add_video

pytestmark = pytest.mark.postgres

ORIGIN = "http://127.0.0.1:5173"
BACKEND_DIR = Path(__file__).resolve().parents[1]


def _require_postgres_url() -> str:
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        if os.environ.get("REQUIRE_POSTGRES_TESTS") == "1":
            pytest.fail("已启用 REQUIRE_POSTGRES_TESTS，但未设置 TEST_POSTGRES_URL。")
        pytest.skip("未设置 TEST_POSTGRES_URL，跳过真实 PostgreSQL 回归测试。")
    return url


@pytest.fixture
def pg_schema():
    url = _require_postgres_url()
    schema = f"test_feedback_{uuid4().hex}"
    admin_engine = sa.create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
    assert admin_engine.dialect.name == "postgresql", "TEST_POSTGRES_URL 必须指向 PostgreSQL 数据库。"

    with admin_engine.begin() as connection:
        connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')

    engine = sa.create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5, "options": f"-c search_path={schema}"},
    )
    try:
        yield engine, url, schema
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        admin_engine.dispose()


@pytest.fixture
def postgres_engine(pg_schema):
    engine, _url, _schema = pg_schema
    with engine.begin() as connection:
        models.metadata.create_all(connection)
    return engine


def _seed_pg_published_video(engine):
    teacher = add_user(engine, f"pg-fb-teacher-{uuid4().hex[:6]}", can_create_course=True)
    course_id = add_course(engine, teacher)
    ta = add_member(engine, course_id, courses.CourseRole.TA, teacher)
    student = add_member(engine, course_id, courses.CourseRole.STUDENT, teacher)
    video_id = add_video(engine, course_id, teacher.id, status="published")
    now = datetime(2026, 12, 29, 8, 0, 0, tzinfo=UTC)
    auth_id = uuid4()
    task_id = uuid4()
    seg_id = uuid4()
    chap_id = uuid4()

    with engine.begin() as conn:
        conn.execute(
            models.videos.update()
            .where(models.videos.c.video_id == video_id)
            .values(
                title="PG 错误反馈测试视频",
                duration_seconds=Decimal("3600"),
                content_version=0,
                published_at=now,
            )
        )
        conn.execute(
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
        conn.execute(
            models.generation_tasks.insert().values(
                task_id=task_id,
                video_id=video_id,
                attempt_no=1,
                progress="succeeded",
                authorization_id=auth_id,
                started_at=now,
                finished_at=now + timedelta(seconds=30),
            )
        )
        conn.execute(
            models.subtitle_segments.insert().values(
                segment_id=seg_id,
                video_id=video_id,
                generation_task_id=task_id,
                sequence_no=1,
                text="PostgreSQL 字幕片段正文",
                start_seconds=Decimal("0"),
                end_seconds=Decimal("60"),
                confirmation="confirmed",
                version=1,
                updated_at=now,
            )
        )
        conn.execute(
            models.chapters.insert().values(
                chapter_id=chap_id,
                video_id=video_id,
                generation_task_id=task_id,
                sequence_no=1,
                title="PostgreSQL 章节一",
                summary="PostgreSQL 章节摘要",
                start_seconds=Decimal("0"),
                end_seconds=Decimal("600"),
                confirmation="confirmed",
                version=1,
                updated_at=now,
            )
        )

    return teacher, ta, student, course_id, video_id, seg_id, chap_id


def test_alembic_0011_upgrade_downgrade_and_constraints_on_postgres(pg_schema):
    engine, _url, schema = pg_schema
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))

    with engine.connect() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        conn.commit()

    inspector = sa.inspect(engine)
    assert "error_feedbacks" in set(inspector.get_table_names(schema=schema))
    indexes = {idx["name"]: idx for idx in inspector.get_indexes("error_feedbacks", schema=schema)}
    assert {
        "uq_error_feedbacks_pending_segment",
        "uq_error_feedbacks_pending_chapter",
        "ix_error_feedbacks_segment_id",
        "ix_error_feedbacks_chapter_id",
        "ix_error_feedbacks_status_submitted_at",
    } <= set(indexes)
    assert indexes["uq_error_feedbacks_pending_segment"]["unique"] is True
    assert indexes["uq_error_feedbacks_pending_chapter"]["unique"] is True

    # 核对真实 PostgreSQL 部分唯一索引谓词（WHERE status = 'pending' AND ... IS NOT NULL）
    with engine.connect() as conn:
        index_defs = dict(
            conn.execute(
                sa.text(
                    "SELECT c.relname, pg_get_indexdef(i.indexrelid) "
                    "FROM pg_index i "
                    "JOIN pg_class c ON c.oid = i.indexrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = :schema AND c.relname IN ("
                    "  'uq_error_feedbacks_pending_segment', 'uq_error_feedbacks_pending_chapter'"
                    ")"
                ),
                {"schema": schema},
            ).all()
        )
    assert "WHERE" in index_defs["uq_error_feedbacks_pending_segment"]
    assert "status = 'pending'" in index_defs["uq_error_feedbacks_pending_segment"]
    assert "segment_id IS NOT NULL" in index_defs["uq_error_feedbacks_pending_segment"]
    assert "WHERE" in index_defs["uq_error_feedbacks_pending_chapter"]
    assert "status = 'pending'" in index_defs["uq_error_feedbacks_pending_chapter"]
    assert "chapter_id IS NOT NULL" in index_defs["uq_error_feedbacks_pending_chapter"]

    teacher, _ta, student, course_id, _video_id, seg_id, chap_id = _seed_pg_published_video(engine)
    now = datetime.now(UTC)

    # 双目标互斥、全量 Unicode 空白（含 U+2003/U+2028/U+2029/U+0085/U+205F）、状态联动与 ON DELETE RESTRICT 在真实 PG 生效
    for blank in ("   ", "\t", "\n", "\u0085", "\u00a0", "\u2003", "\u2028", "\u2029", "\u205f", "\u3000"):
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    models.error_feedbacks.insert().values(
                        feedback_id=uuid4(),
                        segment_id=seg_id,
                        chapter_id=None,
                        submitted_by=student.id,
                        content=blank,
                        status="pending",
                        submitted_at=now,
                        handled_by=None,
                        handled_at=None,
                    )
                )
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(
                models.error_feedbacks.insert().values(
                    feedback_id=uuid4(),
                    segment_id=seg_id,
                    chapter_id=chap_id,
                    submitted_by=student.id,
                    content="双目标非法",
                    status="pending",
                    submitted_at=now,
                    handled_by=None,
                    handled_at=None,
                )
            )
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(
                models.error_feedbacks.insert().values(
                    feedback_id=uuid4(),
                    segment_id=seg_id,
                    chapter_id=None,
                    submitted_by=student.id,
                    content="状态联动非法",
                    status="handled",
                    submitted_at=now,
                    handled_by=None,
                    handled_at=None,
                )
            )

    first_fb = error_feedback.submit_feedback(
        engine,
        course_id,
        student.id,
        error_feedback.FeedbackCreateInput(target_type="subtitle_segment", target_id=seg_id, content="外键保护"),
    )
    # 迁移后的 schema 上端到端验证：待处理限流 -> 处理 -> 再次提交
    with pytest.raises(error_feedback.FeedbackError) as dup_err:
        error_feedback.submit_feedback(
            engine,
            course_id,
            student.id,
            error_feedback.FeedbackCreateInput(target_type="subtitle_segment", target_id=seg_id, content="重复被拒"),
        )
    assert dup_err.value.detail == {"code": "FEEDBACK_ALREADY_PENDING", "feedback_id": str(first_fb.feedback_id)}
    error_feedback.handle_feedback(engine, course_id, first_fb.feedback_id, teacher.id)
    resubmitted = error_feedback.submit_feedback(
        engine,
        course_id,
        student.id,
        error_feedback.FeedbackCreateInput(target_type="subtitle_segment", target_id=seg_id, content="处理后再次提交"),
    )
    assert resubmitted.feedback_id != first_fb.feedback_id
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(models.subtitle_segments.delete().where(models.subtitle_segments.c.segment_id == seg_id))

    # 降级 0010 后再升级回 0011 (head)
    with engine.connect() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0010")
        conn.commit()
    assert "error_feedbacks" not in set(sa.inspect(engine).get_table_names(schema=schema))

    with engine.connect() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        conn.commit()
    assert "error_feedbacks" in set(sa.inspect(engine).get_table_names(schema=schema))
    with engine.connect() as conn:
        assert conn.scalar(sa.select(sa.func.count()).select_from(models.users)) >= 2
        assert conn.scalar(sa.select(models.users.c.id).where(models.users.c.id == teacher.id)) == teacher.id


def test_postgres_feedback_rejects_nul_and_surrogates_and_handles_huge_page(postgres_engine, monkeypatch):
    teacher, _ta, student, course_id, _video_id, seg_id, chap_id = _seed_pg_published_video(postgres_engine)
    actor = {"current": student}
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: postgres_engine)
    monkeypatch.setattr(
        auth_routes,
        "require_authenticated_session",
        lambda _token: auth_routes.AuthenticatedSession(actor["current"], postgres_engine),
    )

    path = f"/api/courses/{course_id}/feedback"
    with TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        nul_resp = client.post(
            path,
            json={"target_type": "subtitle_segment", "target_id": str(seg_id), "content": "A\x00B"},
        )
        assert nul_resp.status_code == 422
        assert nul_resp.json() == {"detail": {"code": "INVALID_REQUEST"}}
        assert nul_resp.headers["cache-control"] == "no-store"

        raw_headers = {"Origin": ORIGIN, "Content-Type": "application/json"}
        for raw_body in (
            f'{{"target_type":"subtitle_segment","target_id":"{seg_id}","content":"bad\\ud800"}}'.encode(),
            f'{{"target_type":"chapter","target_id":"{chap_id}","content":"bad\\udfff"}}'.encode(),
        ):
            resp = client.post(path, content=raw_body, headers=raw_headers)
            assert resp.status_code == 422
            assert resp.json() == {"detail": {"code": "INVALID_REQUEST"}}
            assert resp.headers["cache-control"] == "no-store"

        # 200 个中文字符与 200 个 Emoji 在 PG length() 与应用层口径一致
        assert client.post(
            path, json={"target_type": "subtitle_segment", "target_id": str(seg_id), "content": "中" * 200}
        ).status_code == 201
        assert client.post(
            path, json={"target_type": "chapter", "target_id": str(chap_id), "content": "😀" * 200}
        ).status_code == 201

        actor["current"] = teacher
        huge = client.get(path, params={"page": 99999999999999999999, "page_size": 50})
        assert huge.status_code == 200
        assert huge.json()["items"] == []
        assert huge.json()["total"] == 2 and huge.json()["pending_total"] == 2


@pytest.mark.parametrize("target_type", ["subtitle_segment", "chapter"])
def test_postgres_concurrent_duplicate_submit_maps_cleanly_to_409(postgres_engine, target_type):
    _teacher, _ta, student, course_id, _video_id, seg_id, chap_id = _seed_pg_published_video(postgres_engine)
    target_id = seg_id if target_type == "subtitle_segment" else chap_id
    ready = Barrier(2)

    def do_submit(index: int):
        ready.wait(timeout=10)
        try:
            created = error_feedback.submit_feedback(
                postgres_engine,
                course_id,
                student.id,
                error_feedback.FeedbackCreateInput(
                    target_type=target_type, target_id=target_id, content=f"并发提交 {index}",
                ),
            )
            return ("ok", str(created.feedback_id))
        except error_feedback.FeedbackError as exc:
            return ("err", exc.status_code, exc.detail["code"], exc.detail.get("feedback_id"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(do_submit, [1, 2]))

    ok_items = [item for item in results if item[0] == "ok"]
    err_items = [item for item in results if item[0] == "err"]
    assert len(ok_items) == 1
    winner_id = ok_items[0][1]
    assert err_items == [("err", 409, "FEEDBACK_ALREADY_PENDING", winner_id)]

    with postgres_engine.connect() as conn:
        count = conn.scalar(sa.select(sa.func.count()).select_from(models.error_feedbacks))
    assert count == 1


def test_postgres_concurrent_handle_by_teacher_and_ta_is_idempotent(postgres_engine):
    teacher, ta, student, course_id, _video_id, seg_id, _chap_id = _seed_pg_published_video(postgres_engine)
    created = error_feedback.submit_feedback(
        postgres_engine,
        course_id,
        student.id,
        error_feedback.FeedbackCreateInput(target_type="subtitle_segment", target_id=seg_id, content="并发处理"),
    )
    ready = Barrier(2)

    def do_handle(actor):
        ready.wait(timeout=10)
        return error_feedback.handle_feedback(postgres_engine, course_id, created.feedback_id, actor.id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(do_handle, [teacher, ta]))

    assert first.handled_by == second.handled_by
    assert first.handled_at == second.handled_at
    assert first.handled_by in {teacher.username, ta.username}


def test_postgres_concurrent_submit_and_unpublish_edit_preserve_invariant(postgres_engine):
    _teacher, ta, student, course_id, video_id, _seg_id, chap_id = _seed_pg_published_video(postgres_engine)
    ready = Barrier(2)

    def do_submit():
        ready.wait(timeout=10)
        try:
            created = error_feedback.submit_feedback(
                postgres_engine,
                course_id,
                student.id,
                error_feedback.FeedbackCreateInput(target_type="chapter", target_id=chap_id, content="竞态提交"),
            )
            return ("submitted", str(created.feedback_id))
        except error_feedback.FeedbackError as exc:
            return ("err", exc.status_code, exc.detail["code"])

    def do_edit():
        ready.wait(timeout=10)
        content_review.edit_chapter(
            postgres_engine,
            course_id,
            video_id,
            chap_id,
            ta.id,
            content_review.ChapterEditInput(
                expected_version=1,
                title="竞态重审修改",
                acknowledge_access_suspension=True,
            ),
        )
        return "edited"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_sub = pool.submit(do_submit)
        f_edit = pool.submit(do_edit)
        sub_res = f_sub.result()
        edit_res = f_edit.result()

    assert edit_res == "edited"
    assert sub_res[0] == "submitted" or sub_res == ("err", 409, "CONTENT_NOT_PUBLISHED")

    # 无论谁先提交，视频都处于 pending_review；若学生先提交，反馈仍关联到修改后的最新章节标题
    listing = error_feedback.list_course_feedback(postgres_engine, course_id)
    if sub_res[0] == "submitted":
        assert listing.total == 1
        assert listing.items[0].target_excerpt == "竞态重审修改"
    else:
        assert listing.total == 0


def test_postgres_concurrent_submit_and_subtitle_edit_preserve_invariant(postgres_engine):
    _teacher, ta, student, course_id, video_id, seg_id, _chap_id = _seed_pg_published_video(postgres_engine)
    ready = Barrier(2)

    def do_submit():
        ready.wait(timeout=10)
        try:
            created = error_feedback.submit_feedback(
                postgres_engine,
                course_id,
                student.id,
                error_feedback.FeedbackCreateInput(target_type="subtitle_segment", target_id=seg_id, content="字幕竞态提交"),
            )
            return ("submitted", str(created.feedback_id))
        except error_feedback.FeedbackError as exc:
            return ("err", exc.status_code, exc.detail["code"])

    def do_subtitle_edit():
        ready.wait(timeout=10)
        subtitle_review.save_subtitle(
            postgres_engine,
            course_id,
            video_id,
            seg_id,
            ta.id,
            subtitle_review.SubtitleEdit(
                expected_version=1,
                text="竞态字幕修订正文",
                acknowledge_access_suspension=True,
            ),
        )
        return "edited"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_sub = pool.submit(do_submit)
        f_edit = pool.submit(do_subtitle_edit)
        sub_res = f_sub.result()
        edit_res = f_edit.result()

    assert edit_res == "edited"
    assert sub_res[0] == "submitted" or sub_res == ("err", 409, "CONTENT_NOT_PUBLISHED")
    listing = error_feedback.list_course_feedback(postgres_engine, course_id)
    if sub_res[0] == "submitted":
        assert listing.total == 1
        assert listing.items[0].target_excerpt == "竞态字幕修订正文"
    else:
        assert listing.total == 0


def test_postgres_concurrent_submit_and_publish_preserve_invariant(postgres_engine):
    teacher, _ta, student, course_id, video_id, seg_id, _chap_id = _seed_pg_published_video(postgres_engine)
    with postgres_engine.begin() as conn:
        conn.execute(
            models.videos.update()
            .where(models.videos.c.video_id == video_id)
            .values(video_status="pending_review")
        )
    ready = Barrier(2)

    def do_publish():
        ready.wait(timeout=10)
        content_review.publish_video(postgres_engine, course_id, video_id, teacher.id)
        return "published"

    def do_submit():
        ready.wait(timeout=10)
        try:
            created = error_feedback.submit_feedback(
                postgres_engine,
                course_id,
                student.id,
                error_feedback.FeedbackCreateInput(target_type="subtitle_segment", target_id=seg_id, content="发布竞态"),
            )
            return ("submitted", str(created.feedback_id))
        except error_feedback.FeedbackError as exc:
            return ("err", exc.status_code, exc.detail["code"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_pub = pool.submit(do_publish)
        f_sub = pool.submit(do_submit)
        pub_res = f_pub.result()
        sub_res = f_sub.result()

    assert pub_res == "published"
    assert sub_res[0] == "submitted" or sub_res == ("err", 409, "CONTENT_NOT_PUBLISHED")


def test_postgres_real_unique_conflict_cleared_by_concurrent_handle_retries_to_201(postgres_engine):
    """真实 PostgreSQL 下确定性交错：预检之后插入撞上唯一索引，教师并发处理提交后回查为 None，自动重试返回 201。"""
    teacher, _ta, student, course_id, _video_id, seg_id, _chap_id = _seed_pg_published_video(postgres_engine)
    first = error_feedback.submit_feedback(
        postgres_engine,
        course_id,
        student.id,
        error_feedback.FeedbackCreateInput(target_type="subtitle_segment", target_id=seg_id, content="首条待处理"),
    )

    # 先让线程 B 跳过预检进入 INSERT 撞真实 PG 唯一索引（或制造双线程真正并发写竞争）：
    # 线程 A 在线程 B 刚完成第一次预检（尚未执行 INSERT）前处于已提交 pending 状态，
    # 我们用并发事件让：
    # 1) 线程 B 预检时库里尚未有 first（改为：线程 B 预检返回 None 后暂停，线程 A 立即插入 first 并提交）；
    # 2) 线程 B 继续执行 INSERT -> 命中真实 PG uq_error_feedbacks_pending_segment 冲突并回滚 savepoint；
    # 3) 线程 B 在 savepoint 回滚后、执行 post-conflict 回查前暂停，教师线程 C 立即 handle first 并提交；
    # 4) 线程 B 恢复回查得到 None -> 进入重试迭代 -> 插入成功返回 201！
    # 先把上面预置的 first 标记处理，改由受控线程 A 在步骤 1 提交。
    error_feedback.handle_feedback(postgres_engine, course_id, first.feedback_id, teacher.id)

    b_tid: dict[str, int | None] = {"id": None}
    b_precheck_done = Event()
    a_inserted = Event()
    b_savepoint_rolled_back = Event()
    c_handled = Event()
    holder: dict[str, object] = {}
    stage = {"select_count": 0, "rollback_hit": False}

    def on_after_cursor_execute(_conn, _cursor, statement, _parameters, _context, _executemany):
        if get_ident() != b_tid["id"]:
            return
        sql = statement.lower()
        if "from error_feedbacks" in sql and stage["select_count"] == 0:
            stage["select_count"] = 1
            b_precheck_done.set()
            assert a_inserted.wait(timeout=10), "线程 A 未在超时内插入冲突行"
        elif "rollback to savepoint" in sql and not stage["rollback_hit"]:
            stage["rollback_hit"] = True
            b_savepoint_rolled_back.set()
            assert c_handled.wait(timeout=10), "教师线程 C 未在超时内处理冲突行"

    def thread_a_insert_then_c_handle():
        try:
            assert b_precheck_done.wait(timeout=10)
            colliding = error_feedback.submit_feedback(
                postgres_engine,
                course_id,
                student.id,
                error_feedback.FeedbackCreateInput(target_type="subtitle_segment", target_id=seg_id, content="并发冲突行"),
            )
            holder["colliding_id"] = colliding.feedback_id
        finally:
            a_inserted.set()

        try:
            assert b_savepoint_rolled_back.wait(timeout=10)
            error_feedback.handle_feedback(postgres_engine, course_id, holder["colliding_id"], teacher.id)
        finally:
            c_handled.set()

    def thread_b_submit():
        b_tid["id"] = get_ident()
        return error_feedback.submit_feedback(
            postgres_engine,
            course_id,
            student.id,
            error_feedback.FeedbackCreateInput(target_type="subtitle_segment", target_id=seg_id, content="真实PG重试成功"),
        )

    sa.event.listen(postgres_engine, "after_cursor_execute", on_after_cursor_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_ac = pool.submit(thread_a_insert_then_c_handle)
            f_b = pool.submit(thread_b_submit)
            f_ac.result()
            created = f_b.result()
    finally:
        sa.event.remove(postgres_engine, "after_cursor_execute", on_after_cursor_execute)

    assert stage["rollback_hit"] is True, "未触发真实 PostgreSQL savepoint 唯一冲突回滚"
    assert created.status == "pending"
    assert created.content == "真实PG重试成功"
    assert created.feedback_id != holder["colliding_id"]


def test_postgres_list_snapshot_consistency_and_single_pool_reset(pg_schema):
    engine, url, schema = pg_schema
    with engine.begin() as conn:
        models.metadata.create_all(conn)
    teacher, ta, student, course_id, _video_id, seg_id, chap_id = _seed_pg_published_video(engine)
    created = error_feedback.submit_feedback(
        engine,
        course_id,
        student.id,
        error_feedback.FeedbackCreateInput(target_type="subtitle_segment", target_id=seg_id, content="快照测试"),
    )

    # 1. 确定性验证 REPEATABLE READ 快照：pending_total 与分页列表绝不跨并发提交撕裂
    reader_counted = Event()
    writer_committed = Event()
    reader_tid: dict[str, int | None] = {"id": None}
    interleaved = {"hit": False}

    def on_after_cursor_execute(_conn, _cursor, statement, _parameters, _context, _executemany):
        if (
            not interleaved["hit"]
            and get_ident() == reader_tid["id"]
            and "count(*)" in statement.lower()
            and "error_feedbacks" in statement
        ):
            interleaved["hit"] = True
            reader_counted.set()
            assert writer_committed.wait(timeout=10), "写事务未在超时内提交"

    def concurrent_handle():
        try:
            assert reader_counted.wait(timeout=10), "读事务未在超时内进入计数查询"
            error_feedback.handle_feedback(engine, course_id, created.feedback_id, ta.id)
        finally:
            writer_committed.set()

    def concurrent_list():
        reader_tid["id"] = get_ident()
        return error_feedback.list_course_feedback(engine, course_id, status="pending")

    sa.event.listen(engine, "after_cursor_execute", on_after_cursor_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_write = pool.submit(concurrent_handle)
            f_read = pool.submit(concurrent_list)
            f_write.result()
            snap = f_read.result()
    finally:
        sa.event.remove(engine, "after_cursor_execute", on_after_cursor_execute)

    assert interleaved["hit"] is True
    assert snap.pending_total == 1 and snap.total == 1 and len(snap.items) == 1

    # 2. 单连接池验证 REPEATABLE READ READ ONLY 归还后同一物理连接复位为可写 READ COMMITTED
    single_engine = sa.create_engine(
        url,
        pool_size=1,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5, "options": f"-c search_path={schema}"},
    )
    try:
        with single_engine.connect() as conn:
            pid_before = conn.scalar(sa.text("SELECT pg_backend_pid()"))

        after = error_feedback.list_course_feedback(single_engine, course_id, status="pending")
        assert after.pending_total == 0 and after.items == []

        with single_engine.begin() as conn:
            pid_after, isolation, read_only = conn.execute(
                sa.text(
                    "SELECT pg_backend_pid(), "
                    "current_setting('transaction_isolation'), "
                    "current_setting('transaction_read_only')"
                )
            ).one()
        assert pid_after == pid_before
        assert isolation == "read committed"
        assert read_only == "off"

        next_fb = error_feedback.submit_feedback(
            single_engine,
            course_id,
            student.id,
            error_feedback.FeedbackCreateInput(target_type="chapter", target_id=chap_id, content="单连接写回"),
        )
        handled = error_feedback.handle_feedback(single_engine, course_id, next_fb.feedback_id, teacher.id)
        assert handled.handled_by == teacher.username
    finally:
        single_engine.dispose()
