"""真实 PostgreSQL 环境下的 0009 迁移、约束与审核发布并发回归测试（#17、#18）。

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

from app import auth_routes, content_review, courses, models, subtitle_review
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
    schema = f"test_review_{uuid4().hex}"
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


def _seed_pg_video(engine, *, status: str = "pending_review", confirmation: str = "pending", chapter_count: int = 3):
    teacher = add_user(engine, f"pg-teacher-{uuid4().hex[:6]}", can_create_course=True)
    course_id = add_course(engine, teacher)
    ta = add_member(engine, course_id, courses.CourseRole.TA, teacher)
    video_id = add_video(engine, course_id, teacher.id, status=status)
    now = datetime(2026, 12, 24, 8, 0, 0, tzinfo=UTC)
    auth_id = uuid4()
    task_id = uuid4()
    seg_id = uuid4()
    chapters = [uuid4() for _ in range(chapter_count)]

    with engine.begin() as conn:
        conn.execute(
            models.videos.update()
            .where(models.videos.c.video_id == video_id)
            .values(duration_seconds=Decimal("3600"), content_version=0)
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
                text="PostgreSQL 并发测试字幕",
                start_seconds=Decimal("0"),
                end_seconds=Decimal("60"),
                confirmation=confirmation,
                version=1,
                updated_at=now,
            )
        )
        for index, chap_id in enumerate(chapters, 1):
            conn.execute(
                models.chapters.insert().values(
                    chapter_id=chap_id,
                    video_id=video_id,
                    generation_task_id=task_id,
                    sequence_no=index,
                    title=f"章节 {index}",
                    summary=f"章节 {index} 摘要",
                    start_seconds=Decimal((index - 1) * 300),
                    end_seconds=Decimal(index * 300),
                    confirmation=confirmation,
                    version=1,
                    updated_at=now,
                )
            )
    return teacher, ta, course_id, video_id, seg_id, chapters


def test_alembic_0009_upgrade_downgrade_and_constraints_on_postgres(pg_schema):
    engine, _url, schema = pg_schema
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))

    with engine.connect() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        conn.commit()

    inspector = sa.inspect(engine)
    assert {"alembic_version", "review_submissions", "revision_logs"} <= set(inspector.get_table_names(schema=schema))
    video_cols = {col["name"] for col in inspector.get_columns("videos", schema=schema)}
    assert {"published_at", "content_version"} <= video_cols
    log_cols = {col["name"]: col["type"] for col in inspector.get_columns("revision_logs", schema=schema)}
    assert "JSONB" in str(log_cols["old_value"]).upper()
    assert "JSONB" in str(log_cols["new_value"]).upper()

    # 校验约束生效后再执行降级 0008 与重新升级 head
    teacher, _ta, _course_id, video_id, _seg_id, chapters = _seed_pg_video(engine)
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(
                models.revision_logs.insert().values(
                    revision_id=uuid4(),
                    video_id=video_id,
                    chapter_id=chapters[0],
                    action="confirm",
                    operator_id=teacher.id,
                    old_value={"a": 1},
                    new_value={"a": 2},
                    operated_at=datetime.now(UTC),
                )
            )

    with engine.connect() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0008")
        conn.commit()
    inspector_after_down = sa.inspect(engine)
    assert "revision_logs" not in set(inspector_after_down.get_table_names(schema=schema))
    assert "review_submissions" not in set(inspector_after_down.get_table_names(schema=schema))
    video_cols_after_down = {col["name"] for col in inspector_after_down.get_columns("videos", schema=schema)}
    assert "published_at" not in video_cols_after_down and "content_version" not in video_cols_after_down

    with engine.connect() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        conn.commit()
    assert {"review_submissions", "revision_logs"} <= set(sa.inspect(engine).get_table_names(schema=schema))
    with engine.connect() as conn:
        row = conn.execute(
            sa.select(models.videos.c.content_version, models.videos.c.published_at).where(
                models.videos.c.video_id == video_id
            )
        ).one()
    assert row.content_version == 0 and row.published_at is None


def test_postgres_chapter_edit_rejects_nul_and_surrogates_without_500_or_503(postgres_engine, monkeypatch):
    teacher, _ta, course_id, video_id, _seg_id, chapters = _seed_pg_video(postgres_engine)
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: postgres_engine)
    monkeypatch.setattr(
        auth_routes,
        "require_authenticated_session",
        lambda _token: auth_routes.AuthenticatedSession(teacher, postgres_engine),
    )
    path = f"/api/courses/{course_id}/videos/{video_id}/chapters/{chapters[0]}"
    with TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        for body in (
            {"expected_version": 1, "title": "A\x00B"},
            {"expected_version": 1, "summary": "S\x00T"},
        ):
            resp = client.patch(path, json=body)
            assert resp.status_code == 422
            assert resp.json() == {"detail": {"code": "INVALID_REQUEST"}}
            assert resp.headers["cache-control"] == "no-store"

        raw_headers = {"Origin": ORIGIN, "Content-Type": "application/json"}
        for raw_body in (
            b'{"expected_version":1,"title":"bad\\ud800"}',
            b'{"expected_version":1,"summary":"bad\\udfff"}',
        ):
            resp = client.patch(path, content=raw_body, headers=raw_headers)
            assert resp.status_code == 422
            assert resp.json() == {"detail": {"code": "INVALID_REQUEST"}}
            assert resp.headers["cache-control"] == "no-store"

        # 真实 PostgreSQL Numeric 允许写入 1e1000 与 1e-1000，读稿与发布均须拒绝为 409 而非输出 JSON null 或 0.0
        for bad_end in (Decimal("1e1000"), Decimal("1e-1000")):
            with postgres_engine.begin() as conn:
                conn.execute(
                    models.chapters.update()
                    .where(models.chapters.c.chapter_id == chapters[0])
                    .values(start_seconds=Decimal("0"), end_seconds=bad_end)
                )
            review_resp = client.get(f"/api/courses/{course_id}/videos/{video_id}/review")
            assert review_resp.status_code == 409
            assert review_resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
            assert review_resp.headers["cache-control"] == "no-store"
            edit_resp = client.patch(path, json={"expected_version": 1, "title": "不应带出异常数值"})
            assert edit_resp.status_code == 409
            assert edit_resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
            assert edit_resp.headers["cache-control"] == "no-store"
            pub_resp = client.post(f"/api/courses/{course_id}/videos/{video_id}/publication")
            assert pub_resp.status_code == 409
            assert pub_resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
            assert pub_resp.headers["cache-control"] == "no-store"


def test_postgres_revision_log_restrict_delete(postgres_engine):
    teacher, _ta, course_id, video_id, _seg_id, chapters = _seed_pg_video(postgres_engine)
    content_review.edit_chapter(
        postgres_engine,
        course_id,
        video_id,
        chapters[0],
        teacher.id,
        content_review.ChapterEditInput(expected_version=1, title="触发留痕外键保护"),
    )
    with pytest.raises(IntegrityError):
        with postgres_engine.begin() as conn:
            conn.execute(models.chapters.delete().where(models.chapters.c.chapter_id == chapters[0]))


def test_postgres_concurrent_chapter_edits_prevent_silent_overwrite(postgres_engine):
    teacher, ta, course_id, video_id, _seg_id, chapters = _seed_pg_video(postgres_engine)
    ready = Barrier(2)

    def run_edit(actor):
        ready.wait(timeout=10)
        try:
            res = content_review.edit_chapter(
                postgres_engine,
                course_id,
                video_id,
                chapters[0],
                actor.id,
                content_review.ChapterEditInput(expected_version=1, title=f"由 {actor.username} 修订"),
            )
            return ("ok", res.chapter.title)
        except content_review.ReviewError as exc:
            return ("err", exc.detail["code"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run_edit, [teacher, ta]))

    ok_items = [item for item in results if item[0] == "ok"]
    err_items = [item for item in results if item[0] == "err"]
    assert len(ok_items) == 1
    assert err_items == [("err", "CONTENT_CONFLICT")]

    with postgres_engine.connect() as conn:
        chap = conn.execute(sa.select(models.chapters).where(models.chapters.c.chapter_id == chapters[0])).mappings().one()
        video = conn.execute(sa.select(models.videos).where(models.videos.c.video_id == video_id)).mappings().one()
        log_count = conn.scalar(sa.select(sa.func.count()).select_from(models.revision_logs))
    assert chap["version"] == 2 and chap["title"] == ok_items[0][1]
    assert video["content_version"] == 1
    assert log_count == 1


def test_postgres_concurrent_edit_and_confirm_all_serialize_cleanly(postgres_engine):
    teacher, ta, course_id, video_id, _seg_id, chapters = _seed_pg_video(postgres_engine)
    ready = Barrier(2)

    def do_edit():
        ready.wait(timeout=10)
        content_review.edit_chapter(
            postgres_engine,
            course_id,
            video_id,
            chapters[0],
            ta.id,
            content_review.ChapterEditInput(expected_version=1, title="并发修改标题"),
        )
        return "edited"

    def do_confirm_all():
        ready.wait(timeout=10)
        try:
            res = content_review.confirm_review_items(
                postgres_engine,
                course_id,
                video_id,
                teacher.id,
                content_review.ReviewConfirmInput(
                    target_type="chapter", confirm_all=True, expected_content_version=0,
                ),
            )
            return f"confirmed:{res.confirmed_count}"
        except content_review.ReviewError as exc:
            return exc.detail["code"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_edit = pool.submit(do_edit)
        f_confirm = pool.submit(do_confirm_all)
        edit_res, confirm_res = f_edit.result(), f_confirm.result()

    assert edit_res == "edited"
    assert confirm_res in {"confirmed:3", "CONTENT_CONFLICT"}
    # 无论谁先拿到视频锁，修改后的章节 0 绝不能以 confirmed 结束
    with postgres_engine.connect() as conn:
        ch0 = conn.execute(sa.select(models.chapters).where(models.chapters.c.chapter_id == chapters[0])).mappings().one()
    assert ch0["title"] == "并发修改标题"
    assert ch0["confirmation"] == "pending"


def test_postgres_concurrent_overlapping_targets_no_deadlock_or_double_count(postgres_engine):
    teacher, ta, course_id, video_id, _seg_id, chapters = _seed_pg_video(postgres_engine, chapter_count=3)
    ready = Barrier(2)
    forward = [content_review.ConfirmTargetInput(id=cid, expected_version=1) for cid in chapters]
    reverse = list(reversed(forward))

    def do_confirm(args):
        actor, targets = args
        ready.wait(timeout=10)
        res = content_review.confirm_review_items(
            postgres_engine,
            course_id,
            video_id,
            actor.id,
            content_review.ReviewConfirmInput(target_type="chapter", targets=targets),
        )
        return res.confirmed_count

    with ThreadPoolExecutor(max_workers=2) as pool:
        counts = list(pool.map(do_confirm, [(teacher, forward), (ta, reverse)]))

    assert sum(counts) == 3
    with postgres_engine.connect() as conn:
        log_count = conn.scalar(
            sa.select(sa.func.count()).select_from(models.revision_logs).where(models.revision_logs.c.action == "confirm")
        )
    assert log_count == 3


def test_postgres_concurrent_publish_and_edit_preserve_invariant(postgres_engine):
    teacher, ta, course_id, video_id, _seg_id, chapters = _seed_pg_video(
        postgres_engine, status="pending_review", confirmation="confirmed",
    )
    ready = Barrier(2)

    def do_publish():
        ready.wait(timeout=10)
        try:
            content_review.publish_video(postgres_engine, course_id, video_id, teacher.id)
            return "published"
        except content_review.ReviewError as exc:
            return exc.detail["code"]

    def do_edit():
        ready.wait(timeout=10)
        try:
            content_review.edit_chapter(
                postgres_engine,
                course_id,
                video_id,
                chapters[0],
                ta.id,
                content_review.ChapterEditInput(expected_version=1, title="发布竞态修改"),
            )
            return "edited"
        except content_review.ReviewError as exc:
            return exc.detail["code"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_pub = pool.submit(do_publish)
        f_edit = pool.submit(do_edit)
        pub_res, edit_res = f_pub.result(), f_edit.result()

    # 两种合法串行结果：① 编辑先提交 → 发布返 CONTENT_NOT_CONFIRMED；② 发布先提交 → 编辑返 ACCESS_SUSPENSION_NOT_ACKNOWLEDGED
    assert (pub_res, edit_res) in {
        ("CONTENT_NOT_CONFIRMED", "edited"),
        ("published", "ACCESS_SUSPENSION_NOT_ACKNOWLEDGED"),
    }
    with postgres_engine.connect() as conn:
        video = conn.execute(sa.select(models.videos).where(models.videos.c.video_id == video_id)).mappings().one()
        pending_ch = conn.scalar(
            sa.select(sa.func.count())
            .select_from(models.chapters)
            .where(models.chapters.c.video_id == video_id, models.chapters.c.confirmation == "pending")
        )
    if video["video_status"] == "published":
        assert pending_ch == 0
    else:
        assert video["video_status"] == "pending_review" and pending_ch == 1


def test_postgres_concurrent_double_publish_is_idempotent(postgres_engine):
    teacher, _ta, course_id, video_id, _seg_id, _chapters = _seed_pg_video(
        postgres_engine, status="pending_review", confirmation="confirmed",
    )
    ready = Barrier(2)

    def do_publish(_index):
        ready.wait(timeout=10)
        return content_review.publish_video(postgres_engine, course_id, video_id, teacher.id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(do_publish, [0, 1]))

    assert first.published_at == second.published_at
    with postgres_engine.connect() as conn:
        pub_logs = conn.scalar(
            sa.select(sa.func.count())
            .select_from(models.revision_logs)
            .where(models.revision_logs.c.video_id == video_id, models.revision_logs.c.action == "publish")
        )
    assert pub_logs == 1


def test_postgres_concurrent_targets_confirm_and_edit(postgres_engine):
    teacher, ta, course_id, video_id, _seg_id, chapters = _seed_pg_video(postgres_engine)
    ready = Barrier(2)

    def do_confirm():
        ready.wait(timeout=10)
        try:
            res = content_review.confirm_review_items(
                postgres_engine,
                course_id,
                video_id,
                teacher.id,
                content_review.ReviewConfirmInput(
                    target_type="chapter",
                    targets=[content_review.ConfirmTargetInput(id=chapters[0], expected_version=1)],
                ),
            )
            return f"confirmed:{res.confirmed_count}"
        except content_review.ReviewError as exc:
            return exc.detail["code"]

    def do_edit():
        ready.wait(timeout=10)
        content_review.edit_chapter(
            postgres_engine,
            course_id,
            video_id,
            chapters[0],
            ta.id,
            content_review.ChapterEditInput(expected_version=1, title="勾选与编辑竞态"),
        )
        return "edited"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_conf = pool.submit(do_confirm)
        f_edit = pool.submit(do_edit)
        conf_res, edit_res = f_conf.result(), f_edit.result()

    assert edit_res == "edited"
    assert conf_res in {"confirmed:1", "CONTENT_CONFLICT"}
    with postgres_engine.connect() as conn:
        ch0 = conn.execute(sa.select(models.chapters).where(models.chapters.c.chapter_id == chapters[0])).mappings().one()
    assert ch0["title"] == "勾选与编辑竞态"
    assert ch0["version"] == 2
    assert ch0["confirmation"] == "pending"


def test_postgres_review_read_snapshot_revisions_and_submission(postgres_engine):
    """在真实 PostgreSQL 下确定性验证 REPEATABLE READ 跨提交快照隔离、三路留痕与超大页码。"""
    teacher, ta, course_id, video_id, seg_id, chapters = _seed_pg_video(postgres_engine)

    # 确定性交错：读事务查完 videos 冻结快照后暂停，写事务完成提交后再继续读 chapters/revisions
    reader_fetched_video = Event()
    writer_committed = Event()
    reader_tid: dict[str, int | None] = {"id": None}
    interleaved = {"hit": False}

    def on_after_cursor_execute(_conn, _cursor, statement, _parameters, _context, _executemany):
        if (
            not interleaved["hit"]
            and get_ident() == reader_tid["id"]
            and ("FROM videos" in statement or 'FROM "videos"' in statement)
        ):
            interleaved["hit"] = True
            reader_fetched_video.set()
            assert writer_committed.wait(timeout=10), "写事务未在超时内提交"

    def concurrent_write():
        try:
            assert reader_fetched_video.wait(timeout=10), "读事务未在超时内进入 videos 查询"
            content_review.edit_chapter(
                postgres_engine,
                course_id,
                video_id,
                chapters[0],
                ta.id,
                content_review.ChapterEditInput(expected_version=1, title="PG 章节修订"),
            )
        finally:
            writer_committed.set()

    def concurrent_read():
        reader_tid["id"] = get_ident()
        return content_review.get_video_review(
            postgres_engine, course_id, video_id, segment_page=1, chapter_page=1, page_size=50,
        )

    sa.event.listen(postgres_engine, "after_cursor_execute", on_after_cursor_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_write = pool.submit(concurrent_write)
            f_read = pool.submit(concurrent_read)
            f_write.result()
            snap = f_read.result()
    finally:
        sa.event.remove(postgres_engine, "after_cursor_execute", on_after_cursor_execute)

    assert interleaved["hit"] is True
    snap_ch0 = next(item for item in snap.chapters.items if item.chapter_id == chapters[0])
    assert snap.video.content_version == 0
    assert snap_ch0.version == 1
    assert snap_ch0.title == "章节 1"
    assert snap.revisions == []

    # 写提交后的新读事务可立即看到最新状态
    after_edit = content_review.get_video_review(
        postgres_engine, course_id, video_id, segment_page=1, chapter_page=1, page_size=50,
    )
    after_ch0 = next(item for item in after_edit.chapters.items if item.chapter_id == chapters[0])
    assert after_edit.video.content_version == 1
    assert after_ch0.version == 2
    assert after_ch0.title == "PG 章节修订"
    assert len(after_edit.revisions) == 1

    content_review.confirm_review_items(
        postgres_engine,
        course_id,
        video_id,
        ta.id,
        content_review.ReviewConfirmInput(
            target_type="subtitle_segment",
            targets=[content_review.ConfirmTargetInput(id=seg_id, expected_version=1)],
        ),
    )
    content_review.confirm_review_items(
        postgres_engine,
        course_id,
        video_id,
        teacher.id,
        content_review.ReviewConfirmInput(
            target_type="chapter",
            confirm_all=True,
            expected_content_version=1,
        ),
    )
    sub = content_review.submit_review(postgres_engine, course_id, video_id, ta.id)
    pub = content_review.publish_video(postgres_engine, course_id, video_id, teacher.id)

    review = content_review.get_video_review(
        postgres_engine, course_id, video_id, segment_page=1, chapter_page=1, page_size=50,
    )
    assert review.video.video_status == "published"
    assert review.video.published_at == pub.published_at
    assert review.last_submission is not None and review.last_submission.submission_id == sub.submission_id
    assert {item.target_type for item in review.revisions} == {"video", "subtitle_segment", "chapter"}
    assert {item.action for item in review.revisions} == {"edit", "confirm", "publish"}

    # 超大页码在 PostgreSQL 下同样安全返回空列表而非 503
    huge = content_review.get_video_review(
        postgres_engine, course_id, video_id, segment_page=99999999999999999999, chapter_page=1, page_size=50,
    )
    assert huge.subtitle_segments.items == [] and huge.subtitle_segments.total == 1


def test_postgres_single_pool_connection_resets_readonly_and_isolation_after_review(pg_schema):
    """锁定单连接池，确定性验证 REPEATABLE READ READ ONLY 归还后同一物理连接复位为可写 READ COMMITTED。"""
    engine, url, schema = pg_schema
    with engine.begin() as conn:
        models.metadata.create_all(conn)
    teacher, _ta, course_id, video_id, _seg_id, chapters = _seed_pg_video(engine)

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

        review = content_review.get_video_review(
            single_engine, course_id, video_id, segment_page=1, chapter_page=1, page_size=50,
        )
        assert review.video.video_id == video_id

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

        saved = content_review.edit_chapter(
            single_engine,
            course_id,
            video_id,
            chapters[0],
            teacher.id,
            content_review.ChapterEditInput(expected_version=1, title="单连接复用写回成功"),
        )
        assert saved.chapter.version == 2
        assert saved.chapter.title == "单连接复用写回成功"
    finally:
        single_engine.dispose()


def test_postgres_repair_out_of_range_chapter_and_reject_incomplete_submission(postgres_engine, monkeypatch):
    """在真实 PostgreSQL 17 上验证非法旧范围/高精度越界/空白标题通过 PATCH 修复，及不完整/混批全链路被拒。"""
    teacher, ta, course_id, video_id, _seg_id, chapters = _seed_pg_video(postgres_engine)
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: postgres_engine)
    actor = {"current": ta}
    monkeypatch.setattr(
        auth_routes,
        "require_authenticated_session",
        lambda _token: auth_routes.AuthenticatedSession(actor["current"], postgres_engine),
    )

    base = f"/api/courses/{course_id}/videos/{video_id}"
    exact_big = Decimal("1" + "0" * 999 + "1")
    with TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        # 1) 普通越界（3500..3605）、极端 Numeric（0..1e1000 / 超过28位 / 下溢 1e-1000）与高精度微越界（3600+1e-20）
        #    在真实 PostgreSQL 下均禁止确认且可通过合法 PATCH 修复
        cases = (
            (1, Decimal("3500"), Decimal("3605")),
            (2, Decimal("0"), Decimal("1e1000")),
            (3, Decimal("3500"), Decimal("3600.00000000000000000001")),
            (4, Decimal("0"), Decimal("1e-1000")),
            (5, Decimal("0"), exact_big),
        )
        for expected_ver, bad_start, bad_end in cases:
            with postgres_engine.begin() as conn:
                conn.execute(
                    models.chapters.update()
                    .where(models.chapters.c.chapter_id == chapters[0])
                    .values(start_seconds=bad_start, end_seconds=bad_end)
                )
            bad_confirm = client.post(
                f"{base}/review/confirmations",
                json={"target_type": "chapter", "targets": [{"id": str(chapters[0]), "expected_version": expected_ver}]},
            )
            assert bad_confirm.status_code == 409
            assert bad_confirm.json() == {"detail": {"code": "CONTENT_NOT_READY"}}

            repaired = client.patch(
                f"{base}/chapters/{chapters[0]}",
                json={"expected_version": expected_ver, "start_seconds": 3500, "end_seconds": 3600},
            )
            assert repaired.status_code == 200
            assert repaired.headers["cache-control"] == "no-store"
            assert repaired.json()["chapter"]["start_seconds"] == 3500.0
            assert repaired.json()["chapter"]["end_seconds"] == 3600.0
            assert repaired.json()["chapter"]["version"] == expected_ver + 1

        # PostgreSQL trim() 仅去 ASCII 空格，Unicode 空白标题禁止未修复写回或确认，但可直接修复
        with postgres_engine.begin() as conn:
            conn.execute(
                models.chapters.update()
                .where(models.chapters.c.chapter_id == chapters[0])
                .values(title="\u3000\u00a0")
            )
        assert client.patch(f"{base}/chapters/{chapters[0]}", json={"expected_version": 6, "summary": "未修标题"}).status_code == 409
        assert client.patch(f"{base}/chapters/{chapters[0]}", json={"expected_version": 6, "title": "修复后标题"}).status_code == 200

        # 修复后读稿正常返回 200
        assert client.get(f"{base}/review").status_code == 200

        # 2) attempt 2 标记 succeeded 但无内容行（attempt 1 残留）时，读稿/编辑/确认/提交/发布均须返回 409 CONTENT_NOT_READY
        now = datetime.now(UTC)
        with postgres_engine.begin() as conn:
            auth_id = conn.scalar(
                sa.select(models.external_processing_authorizations.c.authorization_id).where(
                    models.external_processing_authorizations.c.video_id == video_id
                )
            )
            conn.execute(
                models.generation_tasks.insert().values(
                    task_id=uuid4(),
                    video_id=video_id,
                    attempt_no=2,
                    progress="succeeded",
                    authorization_id=auth_id,
                    started_at=now,
                    finished_at=now,
                )
            )
        responses = [
            client.get(f"{base}/review"),
            client.patch(f"{base}/chapters/{chapters[0]}", json={"expected_version": 7, "title": "坏批次禁止写"}),
            client.post(
                f"{base}/review/confirmations",
                json={"target_type": "chapter", "targets": [{"id": str(chapters[0]), "expected_version": 7}]},
            ),
            client.post(
                f"{base}/review/confirmations",
                json={"target_type": "chapter", "confirm_all": True, "expected_content_version": 6},
            ),
            client.post(f"{base}/review/submissions"),
        ]
        actor["current"] = teacher
        responses.append(client.post(f"{base}/publication"))
        for resp in responses:
            assert resp.status_code == 409
            assert resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
            assert resp.headers["cache-control"] == "no-store"

    with postgres_engine.connect() as conn:
        sub_count = conn.scalar(
            sa.select(sa.func.count())
            .select_from(models.review_submissions)
            .where(models.review_submissions.c.video_id == video_id)
        )
        edit_logs = conn.execute(
            sa.select(models.revision_logs.c.old_value, models.revision_logs.c.new_value)
            .where(models.revision_logs.c.chapter_id == chapters[0], models.revision_logs.c.action == "edit")
        ).mappings().all()
    assert sub_count == 0
    by_ver = {row["new_value"]["version"]: row for row in edit_logs}
    assert set(by_ver) == {2, 3, 4, 5, 6, 7}
    assert by_ver[2]["old_value"] == {"end_seconds": 3605.0, "version": 1}
    assert by_ver[2]["new_value"] == {"end_seconds": 3600.0, "version": 2}
    assert by_ver[3]["old_value"] == {"start_seconds": 0.0, "end_seconds": "1E+1000", "version": 2}
    assert by_ver[3]["new_value"] == {"start_seconds": 3500.0, "end_seconds": 3600.0, "version": 3}
    assert by_ver[4]["old_value"] == {"end_seconds": "3600.00000000000000000001", "version": 3}
    assert by_ver[4]["new_value"] == {"end_seconds": 3600.0, "version": 4}
    assert by_ver[5]["old_value"] == {"start_seconds": 0.0, "end_seconds": "1E-1000", "version": 4}
    assert by_ver[5]["new_value"] == {"start_seconds": 3500.0, "end_seconds": 3600.0, "version": 5}
    assert by_ver[6]["old_value"] == {"start_seconds": 0.0, "end_seconds": str(exact_big), "version": 5}
    assert by_ver[6]["new_value"] == {"start_seconds": 3500.0, "end_seconds": 3600.0, "version": 6}
    assert by_ver[7]["old_value"] == {"title": "\u3000\u00a0", "version": 6}
    assert by_ver[7]["new_value"] == {"title": "修复后标题", "version": 7}


def test_postgres_subtitle_review_boundaries_repair_and_full_flow(postgres_engine, monkeypatch):
    """真实 PostgreSQL 下验证字幕校对的批次一致性、时长守卫、极端数值修复、文本修复及全链路闭环（#104）。"""
    teacher, ta, course_id, video_id, seg_id, chapters = _seed_pg_video(postgres_engine)
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: postgres_engine)
    actor = {"current": ta}
    monkeypatch.setattr(
        auth_routes,
        "require_authenticated_session",
        lambda _token: auth_routes.AuthenticatedSession(actor["current"], postgres_engine),
    )

    base = f"/api/courses/{course_id}/videos/{video_id}"
    seg_url = f"{base}/subtitle-segments/{seg_id}"
    exact_big = Decimal("1" + "0" * 999 + "1")

    with TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        # 1) 非法视频时长（NULL / 0 / 1e1000 / 1e-1000）均返 409 CONTENT_NOT_READY 且不触发 float 溢出
        for bad_duration in (None, Decimal("0"), Decimal("1e1000"), Decimal("1e-1000")):
            with postgres_engine.begin() as conn:
                conn.execute(
                    models.videos.update()
                    .where(models.videos.c.video_id == video_id)
                    .values(duration_seconds=bad_duration)
                )
            for payload in (
                {"expected_version": 1, "text": "时长异常禁止写"},
                {"expected_version": 1, "start_seconds": 0, "end_seconds": 10},
            ):
                resp = client.patch(seg_url, json=payload)
                assert resp.status_code == 409
                assert resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
                assert resp.headers["cache-control"] == "no-store"

        with postgres_engine.begin() as conn:
            conn.execute(
                models.videos.update()
                .where(models.videos.c.video_id == video_id)
                .values(duration_seconds=Decimal("3600"))
            )

        # 2) 普通越界、极端 Numeric、高精度微越界与起点/终点下溢：纯改文本被拒，冲突口径对齐，合法 PATCH 可修复并无损留痕
        cases = (
            (1, Decimal("3500"), Decimal("3605"), True, 3500, 3600),
            (2, Decimal("0"), Decimal("1e1000"), False, 3500, 3600),
            (3, Decimal("3500"), Decimal("3600.00000000000000000001"), True, 3500, 3599),
            (4, Decimal("0"), Decimal("1e-1000"), False, 3500, 3600),
            (5, Decimal("0"), exact_big, False, 3500, 3600),
            (6, Decimal("1e-1000"), Decimal("3600"), False, 0, 3600),
        )
        for expected_ver, bad_start, bad_end, serializable, target_start, target_end in cases:
            with postgres_engine.begin() as conn:
                conn.execute(
                    models.subtitle_segments.update()
                    .where(models.subtitle_segments.c.segment_id == seg_id)
                    .values(start_seconds=bad_start, end_seconds=bad_end)
                )

            text_only = client.patch(seg_url, json={"expected_version": expected_ver, "text": "未修时间禁止写入"})
            assert text_only.status_code == 409
            assert text_only.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
            assert text_only.headers["cache-control"] == "no-store"

            stale = client.patch(
                seg_url,
                json={"expected_version": 99, "start_seconds": target_start, "end_seconds": target_end},
            )
            assert stale.status_code == 409
            assert stale.headers["cache-control"] == "no-store"
            if serializable:
                assert stale.json()["detail"]["code"] == "CONTENT_CONFLICT"
                assert stale.json()["detail"]["current"]["version"] == expected_ver
            else:
                assert stale.json() == {"detail": {"code": "CONTENT_NOT_READY"}}

            repaired = client.patch(
                seg_url,
                json={"expected_version": expected_ver, "start_seconds": target_start, "end_seconds": target_end},
            )
            assert repaired.status_code == 200
            assert repaired.headers["cache-control"] == "no-store"
            seg_body = repaired.json()["segment"]
            assert seg_body["start_seconds"] == float(target_start)
            assert seg_body["end_seconds"] == float(target_end)
            assert seg_body["version"] == expected_ver + 1

        # 3) Unicode 空白旧字幕文本：纯改时间被拒，文本修复放行
        with postgres_engine.begin() as conn:
            conn.execute(
                models.subtitle_segments.update()
                .where(models.subtitle_segments.c.segment_id == seg_id)
                .values(text="\u3000\u00a0")
            )
        assert client.patch(
            seg_url, json={"expected_version": 7, "start_seconds": 0, "end_seconds": 60},
        ).status_code == 409
        repaired_text = client.patch(seg_url, json={"expected_version": 7, "text": "PostgreSQL 修复后字幕"})
        assert repaired_text.status_code == 200
        assert repaired_text.json()["segment"]["version"] == 8

        # 4) 修复后读稿—全量确认—提交审核—发布全链路畅通
        review_resp = client.get(f"{base}/review")
        assert review_resp.status_code == 200
        content_ver = review_resp.json()["video"]["content_version"]
        for target_type in ("subtitle_segment", "chapter"):
            conf = client.post(
                f"{base}/review/confirmations",
                json={"target_type": target_type, "confirm_all": True, "expected_content_version": content_ver},
            )
            assert conf.status_code == 200
        assert client.post(f"{base}/review/submissions").status_code == 201
        actor["current"] = teacher
        pub = client.post(f"{base}/publication")
        assert pub.status_code == 200 and pub.json()["video_status"] == "published"

        # 5) 混批（attempt 2 succeeded 但字幕/章节仍残留 attempt 1）与最新尝试非 succeeded 均阻断字幕校对
        now = datetime.now(UTC)
        with postgres_engine.begin() as conn:
            auth_id = conn.scalar(
                sa.select(models.external_processing_authorizations.c.authorization_id).where(
                    models.external_processing_authorizations.c.video_id == video_id
                )
            )
            attempt2 = uuid4()
            conn.execute(
                models.generation_tasks.insert().values(
                    task_id=attempt2,
                    video_id=video_id,
                    attempt_no=2,
                    progress="succeeded",
                    authorization_id=auth_id,
                    started_at=now,
                    finished_at=now,
                )
            )
            # 仅迁走一章，制造真实混批
            conn.execute(
                models.chapters.update()
                .where(models.chapters.c.chapter_id == chapters[0])
                .values(generation_task_id=attempt2)
            )
        mixed_resp = client.patch(
            seg_url,
            json={"expected_version": 8, "text": "混批禁止改", "acknowledge_access_suspension": True},
        )
        assert mixed_resp.status_code == 409
        assert mixed_resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
        assert mixed_resp.headers["cache-control"] == "no-store"

        with postgres_engine.begin() as conn:
            conn.execute(
                models.generation_tasks.insert().values(
                    task_id=uuid4(),
                    video_id=video_id,
                    attempt_no=3,
                    progress="failed",
                    failure_reason="最新尝试失败",
                    authorization_id=auth_id,
                    started_at=now + timedelta(seconds=1),
                    finished_at=now + timedelta(seconds=2),
                )
            )
        failed_resp = client.patch(
            seg_url,
            json={"expected_version": 8, "text": "失败批次禁止改", "acknowledge_access_suspension": True},
        )
        assert failed_resp.status_code == 409
        assert failed_resp.json() == {"detail": {"code": "CONTENT_NOT_READY"}}
        assert failed_resp.headers["cache-control"] == "no-store"

    with postgres_engine.connect() as conn:
        edit_logs = conn.execute(
            sa.select(models.revision_logs.c.old_value, models.revision_logs.c.new_value)
            .where(models.revision_logs.c.segment_id == seg_id, models.revision_logs.c.action == "edit")
        ).mappings().all()
    by_ver = {row["new_value"]["version"]: row for row in edit_logs}
    assert set(by_ver) == {2, 3, 4, 5, 6, 7, 8}
    assert by_ver[2]["old_value"] == {"end_seconds": 3605.0, "version": 1}
    assert by_ver[2]["new_value"] == {"end_seconds": 3600.0, "version": 2}
    assert by_ver[3]["old_value"] == {"start_seconds": 0.0, "end_seconds": "1E+1000", "version": 2}
    assert by_ver[3]["new_value"] == {"start_seconds": 3500.0, "end_seconds": 3600.0, "version": 3}
    assert by_ver[4]["old_value"] == {"end_seconds": "3600.00000000000000000001", "version": 3}
    assert by_ver[4]["new_value"] == {"end_seconds": 3599.0, "version": 4}
    assert by_ver[5]["old_value"] == {"start_seconds": 0.0, "end_seconds": "1E-1000", "version": 4}
    assert by_ver[5]["new_value"] == {"start_seconds": 3500.0, "end_seconds": 3600.0, "version": 5}
    assert by_ver[6]["old_value"] == {"start_seconds": 0.0, "end_seconds": str(exact_big), "version": 5}
    assert by_ver[6]["new_value"] == {"start_seconds": 3500.0, "end_seconds": 3600.0, "version": 6}
    assert by_ver[7]["old_value"] == {"start_seconds": "1E-1000", "version": 6}
    assert by_ver[7]["new_value"] == {"start_seconds": 0.0, "version": 7}
    assert by_ver[8]["old_value"] == {"text": "\u3000\u00a0", "version": 7}
    assert by_ver[8]["new_value"] == {"text": "PostgreSQL 修复后字幕", "version": 8}


def test_postgres_concurrent_subtitle_edit_and_publish_preserve_invariant(postgres_engine):
    """跨模块并发回归：字幕校对与教师发布共享视频行锁，不得出现已发布视频残留未确认字幕。"""
    teacher, ta, course_id, video_id, seg_id, _chapters = _seed_pg_video(
        postgres_engine, status="pending_review", confirmation="confirmed",
    )
    ready = Barrier(2)

    def do_publish():
        ready.wait(timeout=10)
        try:
            content_review.publish_video(postgres_engine, course_id, video_id, teacher.id)
            return "published"
        except content_review.ReviewError as exc:
            return exc.detail["code"]

    def do_subtitle_edit():
        ready.wait(timeout=10)
        try:
            subtitle_review.save_subtitle(
                postgres_engine,
                course_id,
                video_id,
                seg_id,
                ta.id,
                subtitle_review.SubtitleEdit(expected_version=1, text="跨模块发布竞态字幕修订"),
            )
            return "edited"
        except subtitle_review.EditError as exc:
            return exc.detail["code"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_pub = pool.submit(do_publish)
        f_edit = pool.submit(do_subtitle_edit)
        pub_res, edit_res = f_pub.result(), f_edit.result()

    assert (pub_res, edit_res) in {
        ("CONTENT_NOT_CONFIRMED", "edited"),
        ("published", "ACCESS_SUSPENSION_NOT_ACKNOWLEDGED"),
    }
    with postgres_engine.connect() as conn:
        video = conn.execute(sa.select(models.videos).where(models.videos.c.video_id == video_id)).mappings().one()
        pending_seg = conn.scalar(
            sa.select(sa.func.count())
            .select_from(models.subtitle_segments)
            .where(
                models.subtitle_segments.c.video_id == video_id,
                models.subtitle_segments.c.confirmation == "pending",
            )
        )
    if video["video_status"] == "published":
        assert pending_seg == 0
    else:
        assert video["video_status"] == "pending_review" and pending_seg == 1
