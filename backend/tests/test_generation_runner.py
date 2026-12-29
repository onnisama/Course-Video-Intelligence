"""#86 进程内交接，使用 0007/0008 对应的正式表模型和真实授权逻辑。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from shutil import which
import tempfile
from threading import Event
from unittest.mock import Mock, call
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app import media_tools, models, processing_authorization as authz, video_generation
from app.generation_runner import run_generation
from app.generation_tasks import GenerationRequest
from app.generation_worker import GenerationFailure, GenerationSuccess, record_outcome
from tests.generation_sample import SampleASR, SampleLLM, make_sample
from tests.support import add_course, add_user, add_video


@pytest.fixture
def tables():
    return models.metadata.tables


def authorize(engine, course_id, video_id, teacher_id):
    return authz.confirm_authorization(engine, course_id, video_id, teacher_id, authz.AuthorizationInput(
        services=["asr", "llm"], data_categories=["audio", "subtitle_text"],
        recipients={"asr": "bailian", "llm": "tongji"},
        purpose=authz.ProcessingPurpose.SUBTITLE_AND_CHAPTER_GENERATION,
    )).authorization_id


def admit(engine, tables, job):
    with engine.begin() as db:
        authorized = authz.require_generation_authorization(db, job.course_id, job.video_id)
        assert authorized == job.authorization_id
        db.execute(tables["generation_tasks"].insert().values(
            task_id=job.task_id, video_id=job.video_id, attempt_no=job.attempt_no, authorization_id=authorized,
            progress="processing", started_at=datetime.now(UTC),
        ))


@pytest.fixture
def job(engine, tables, tmp_path, monkeypatch):
    teacher = add_user(engine, "teacher", can_create_course=True)
    course_id = add_course(engine, teacher)
    video_id = add_video(engine, course_id, teacher.id)
    job = GenerationRequest(
        course_id=course_id, video_id=video_id, task_id=uuid4(), attempt_no=1,
        authorization_id=authorize(engine, course_id, video_id, teacher.id),
        storage_key=f"{course_id}/{video_id}.mp4", services=("asr", "llm"),
    )
    admit(engine, tables, job)
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    yield job
    assert not list(scratch.iterdir())


@pytest.fixture
def services(engine):
    asr, llm = Mock(spec=SampleASR), Mock(spec=SampleLLM)
    asr.transcribe.return_value = [{"text": "合成字幕", "start_seconds": 0, "end_seconds": 12}]
    llm.generate_chapters.return_value = [{
        "title": "标题", "summary": "摘要", "first_sequence_no": 1, "last_sequence_no": 1,
    }]
    return dict(engine=engine, asr=asr, llm=llm)


@pytest.fixture
def media(job, tmp_path, monkeypatch):
    source = tmp_path / job.storage_key
    source.parent.mkdir()
    source.write_bytes(b"synthetic")

    def extract(original, output):
        assert original == source
        output.write_bytes(b"audio")
        return media_tools.AudioTiming(Decimal(12), Decimal(0))

    probe = Mock(side_effect=extract)
    monkeypatch.setattr(video_generation, "extract_audio", probe)
    yield probe
    assert source.read_bytes() == b"synthetic"


def rows(engine, table):
    with engine.connect() as db:
        return db.execute(sa.select(table)).mappings().all()


def assert_empty(engine, tables):
    assert rows(engine, tables["videos"])[0].duration_seconds is None
    assert not rows(engine, tables["subtitle_segments"])
    assert not rows(engine, tables["chapters"])


@pytest.mark.parametrize(("table", "pk", "fields", "invalid_content"), [
    (models.subtitle_segments, "segment_id", {"text": "字幕"}, [{"text": "   "}]),
    (models.chapters, "chapter_id", {"title": "标题", "summary": "摘要"}, [
        {"title": ""}, {"summary": " "}, {"title": "字" * 201}, {"summary": "字" * 2001},
    ]),
])
def test_generation_content_constraints(engine, job, table, pk, fields, invalid_content):
    """0008 的内容行只能属于同一视频的真实任务，且初始可交给审核模块。"""
    teacher_id = rows(engine, models.videos)[0].uploaded_by
    other_video = add_video(engine, job.course_id, teacher_id)
    common = dict(
        video_id=job.video_id, generation_task_id=job.task_id, sequence_no=1, start_seconds=0,
        end_seconds=Decimal("1.125"), updated_at=datetime.now(UTC), **fields,
    )

    def insert(**overrides):
        with engine.begin() as db:
            db.execute(table.insert(), {**common, pk: uuid4(), **overrides})

    for invalid in [
        {"video_id": other_video}, {"generation_task_id": uuid4()}, {"sequence_no": 0},
        {"start_seconds": -1}, {"end_seconds": 0}, {"end_seconds": -1},
        {"confirmation": "published"}, {"version": 0}, *invalid_content,
    ]:
        with pytest.raises(sa.exc.IntegrityError):
            insert(**invalid)
    insert()
    with pytest.raises(sa.exc.IntegrityError):
        insert()  # 主键不同也不能重复使用同一视频内的序号。
    row, = rows(engine, table)
    assert (row.confirmation, row.version, row.end_seconds) == ("pending", 1, Decimal("1.125"))


def test_content_outside_video_rolls_back_duration(engine, tables, job, services, media, monkeypatch):
    """即使上游绕过了时间校验，入库时仍须拒绝超出视频时长的章节。"""
    batch = video_generation.GeneratedContent(
        job.task_id, job.video_id, Decimal("12"),
        (video_generation.SubtitleSegment(1, "字幕", Decimal(0), Decimal("12")),),
        (video_generation.Chapter(1, "标题", "摘要", Decimal(0), Decimal("12.001")),),
    )
    monkeypatch.setattr("app.generation_runner.generate_content", Mock(return_value=batch))
    outcome = run_generation(job, **services)
    assert isinstance(outcome, GenerationFailure) and "超出视频时长" in outcome.failure_reason
    assert_empty(engine, tables)


def test_adjacent_1ms_subtitles_preserved(engine, tables, job, services, media):
    """C-01 / #112：相邻 1 ms 字幕片段经生成入库与回报核对后保留精确起止时间。"""
    services["asr"].transcribe.return_value = [
        {"text": "第一句", "start_seconds": 1.001, "end_seconds": 1.002},
        {"text": "第二句", "start_seconds": 1.002, "end_seconds": 2.0},
    ]
    services["llm"].generate_chapters.return_value = [
        {"title": "相邻毫秒章节", "summary": "合成摘要", "first_sequence_no": 1, "last_sequence_no": 2},
    ]
    outcome = run_generation(job, **services)
    assert outcome == GenerationSuccess(job.task_id, 2, 1, 12.0)
    assert record_outcome(engine, job, outcome)
    subtitles = sorted(rows(engine, tables["subtitle_segments"]), key=lambda s: s.sequence_no)
    chapter, = rows(engine, tables["chapters"])
    assert [(s.sequence_no, s.start_seconds, s.end_seconds) for s in subtitles] == [
        (1, Decimal("1.001"), Decimal("1.002")),
        (2, Decimal("1.002"), Decimal("2")),
    ]
    assert (chapter.start_seconds, chapter.end_seconds) == (Decimal("1.001"), Decimal("2"))


@pytest.mark.skipif(not (which("ffprobe") and which("ffmpeg")), reason="需要 FFmpeg 和 FFprobe")
def test_12s_dispatch_and_replayed_batch(engine, tables, job, tmp_path, monkeypatch):
    """C-01/C-05 真实样片、外发授权、事务及批次回报。模拟 A 在成功回报前中断。"""
    monkeypatch.delenv("FFPROBE_PATH", raising=False)
    monkeypatch.delenv("FFMPEG_PATH", raising=False)
    source = tmp_path / job.storage_key
    make_sample(source)
    original = source.read_bytes()
    asr, llm = Mock(wraps=SampleASR()), Mock(wraps=SampleLLM())
    check = Mock(wraps=authz.require_provider_authorization)
    monkeypatch.setattr(authz, "require_provider_authorization", check)
    result = run_generation(job, engine=engine, asr=asr, llm=llm)
    assert result == GenerationSuccess(job.task_id, 2, 1, 12.0)
    assert check.call_args_list == [
        call(engine, job.video_id, job.authorization_id, "asr"),
        call(engine, job.video_id, job.authorization_id, "llm"),
    ]
    assert rows(engine, tables["generation_tasks"])[0].progress == "processing"
    video, = rows(engine, tables["videos"])
    assert (video.duration_seconds, video.video_status) == (12, "draft")
    subtitles = sorted(rows(engine, tables["subtitle_segments"]), key=lambda s: s.sequence_no)
    chapter, = rows(engine, tables["chapters"])
    for row in [*subtitles, chapter]:
        assert (row.generation_task_id, row.video_id, row.confirmation, row.version) == (
            job.task_id, job.video_id, "pending", 1,
        )
    assert [(s.start_seconds, s.end_seconds) for s in subtitles] == [(0, 5), (5, 12)]
    assert (chapter.start_seconds, chapter.end_seconds, chapter.title) == (0, 12, "软件测试与边界值")
    assert chapter.summary and source.read_bytes() == original
    assert run_generation(job, engine=engine, asr=asr, llm=llm) == "reconcile"
    assert asr.transcribe.call_count == llm.generate_chapters.call_count == 1
    assert check.call_count == 2
    assert rows(engine, tables["chapters"]) == [chapter]


@pytest.mark.parametrize("change, message", [
    ("revoke", "撤销"), ("renew", "续签"), ("expired", "过期"), ("partial", "范围不足"),
])
@pytest.mark.parametrize("after_asr", [False, True])
def test_authorization_changes(engine, tables, job, services, media, change, message, after_asr):
    """C-02 受理后变更授权，旧任务不得借用新授权。"""
    teacher = rows(engine, tables["videos"])[0].uploaded_by

    def change_authorization():
        if change == "revoke":
            authz.revoke_authorization(engine, job.course_id, job.video_id, teacher)
        elif change == "renew":
            assert authorize(engine, job.course_id, job.video_id, teacher) != job.authorization_id
        else:
            now = datetime.now(UTC)
            values = (
                dict(services=["asr"], data_categories=["audio"], recipients={"asr": "bailian"})
                if change == "partial"
                else dict(confirmed_at=now - timedelta(hours=2), valid_until=now - timedelta(hours=1))
            )
            with engine.begin() as db:
                db.execute(models.external_processing_authorizations.update().values(**values))

    if after_asr:
        def transcribe(audio):
            change_authorization()
            return services["asr"].transcribe.return_value
        services["asr"].transcribe.side_effect = transcribe
    else:
        change_authorization()
    result = run_generation(job, **services)
    assert isinstance(result, GenerationFailure) and "授权" in result.failure_reason
    assert message in result.failure_reason
    assert services["asr"].transcribe.call_count == int(after_asr)
    services["llm"].generate_chapters.assert_not_called()
    assert_empty(engine, tables)


@pytest.mark.parametrize("replacement", ["asr_only", "expired"])
def test_preflight_only_checks_original_authorization(engine, tables, job, services, media, replacement):
    """续签的新授权范围或有效期不能改变旧任务的失败原因。"""
    teacher = rows(engine, tables["videos"])[0].uploaded_by
    if replacement == "asr_only":
        authz.confirm_authorization(engine, job.course_id, job.video_id, teacher, authz.AuthorizationInput(
            services=["asr"], data_categories=["audio"], recipients={"asr": "bailian"},
            purpose=authz.ProcessingPurpose.SUBTITLE_GENERATION,
        ))
    else:
        renewed = authorize(engine, job.course_id, job.video_id, teacher)
        now = datetime.now(UTC)
        grants = models.external_processing_authorizations
        with engine.begin() as db:
            db.execute(grants.update().where(grants.c.authorization_id == renewed).values(
                confirmed_at=now - timedelta(hours=2), valid_until=now - timedelta(hours=1),
            ))

    failure = run_generation(job, **services)
    assert isinstance(failure, GenerationFailure) and "续签替换" in failure.failure_reason
    media.assert_not_called()
    services["asr"].transcribe.assert_not_called()
    services["llm"].generate_chapters.assert_not_called()
    assert_empty(engine, tables)


@pytest.mark.parametrize("failure", [
    authz.ProcessingAuthorizationError(409, "AUTHORIZATION_EXPIRED"),
    RuntimeError("private settings"), False,
])
def test_injected_check_send_fails_closed(engine, tables, job, services, media, failure, caplog):
    check = Mock(side_effect=[None, failure])
    result = run_generation(job, check_send=check, **services)
    assert check.call_args_list == [call(job, "asr", "audio"), call(job, "llm", "subtitle_text")]
    assert isinstance(result, GenerationFailure) and "授权" in result.failure_reason
    if isinstance(failure, authz.ProcessingAuthorizationError):
        assert "过期" in result.failure_reason
    assert "private" not in repr(result) + caplog.text
    services["llm"].generate_chapters.assert_not_called()
    assert_empty(engine, tables)


@pytest.mark.parametrize("changed", [
    dict(video_id=uuid4()), dict(course_id=uuid4()), dict(storage_key="elsewhere.mp4"),
    dict(authorization_id=uuid4()), dict(attempt_no=2), dict(task_id=uuid4()),
])
def test_misdirected_dispatch_never_opens_media(job, services, media, changed):
    assert run_generation(replace(job, **changed), **services) == "ignored"
    media.assert_not_called()
    services["asr"].transcribe.assert_not_called()


def test_concurrent_duplicate_does_not_send_twice(job, services, media):
    started, resume = Event(), Event()

    def recognize(audio):
        started.set()
        assert resume.wait(5)
        return services["asr"].transcribe.return_value

    services["asr"].transcribe.side_effect = recognize
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run_generation, job, **services)
        try:
            assert started.wait(5)
            assert pool.submit(run_generation, job, **services).result(timeout=2) == "ignored"
        finally:
            resume.set()
        assert isinstance(first.result(timeout=5), GenerationSuccess)
    assert media.call_count == services["asr"].transcribe.call_count == services["llm"].generate_chapters.call_count == 1


@pytest.mark.parametrize("during", ["asr", "llm"])
def test_old_task_stops_before_next_send_or_write(engine, tables, job, services, media, during):
    target = services["asr"].transcribe if during == "asr" else services["llm"].generate_chapters

    def timed_out(data):
        assert record_outcome(engine, job, GenerationFailure("已超时"))
        return target.return_value

    target.side_effect = timed_out
    assert run_generation(job, **services) == "ignored"
    assert services["llm"].generate_chapters.call_count == int(during == "llm")
    assert_empty(engine, tables)


@pytest.mark.parametrize(("rejection", "reason"), [
    ("ABORT, 'private database detail'", "生成结果保存失败"),
    ("IGNORE", "生成结果未完整保存"),
])
def test_rollback_then_retry_with_original_media(engine, tables, job, services, media, rejection, reason):
    """C-04 章节写入失败使前面的时长、字幕一起回滚。A 另建新尝试。"""
    with engine.begin() as db:
        db.exec_driver_sql(f"""CREATE TRIGGER reject_chapter BEFORE INSERT ON chapters
                             BEGIN SELECT RAISE({rejection}); END""")
    failure = run_generation(job, **services)
    assert isinstance(failure, GenerationFailure) and reason in failure.failure_reason
    assert "private" not in failure.failure_reason
    assert_empty(engine, tables)
    # A 尚未来得及把 T1 标成失败，此时重复派发也不能重新调用外部服务。
    assert run_generation(job, **services) == "ignored"
    with engine.begin() as db:
        db.exec_driver_sql("DROP TRIGGER reject_chapter")
    assert record_outcome(engine, job, failure)
    second = replace(job, task_id=uuid4(), attempt_no=2)
    admit(engine, tables, second)
    assert run_generation(job, **services) == "ignored"
    result = run_generation(second, **services)
    assert isinstance(result, GenerationSuccess) and result.result_batch_id == second.task_id
    assert rows(engine, tables["subtitle_segments"])[0].generation_task_id == second.task_id
    assert media.call_count == 2


@pytest.mark.parametrize("committed", [True, False])
def test_lost_commit_acknowledgement_never_reports_failure(engine, tables, job, services, media, monkeypatch, committed):
    """C-05 COMMIT 前后断连均交给 A 核对。等待确认期间不能再次调用生成服务。"""
    do_commit = engine.dialect.do_commit

    def commit_then_disconnect(connection):
        if committed:
            do_commit(connection)
        else:
            connection.rollback()
        raise sa.exc.OperationalError("commit", None, RuntimeError("private detail"))

    with monkeypatch.context() as patch:
        patch.setattr(engine.dialect, "do_commit", commit_then_disconnect)
        assert run_generation(job, **services) == "reconcile"
    assert len(rows(engine, tables["chapters"])) == int(committed)
    assert run_generation(job, **services) == "reconcile"
    assert media.call_count == 1


@pytest.mark.parametrize("kind", ["asr", "llm", "timeout", "validation"])
def test_failure_report_not_reexecuted_before_ack(engine, tables, job, services, media, kind, caplog):
    target = services["llm"].generate_chapters if kind == "llm" else services["asr"].transcribe
    if kind == "validation":
        target.return_value = []
    else:
        target.side_effect = TimeoutError("private") if kind == "timeout" else RuntimeError("private")
    failure = run_generation(job, **services)
    expected = {"asr": "语音识别服务调用失败", "llm": "章节生成服务调用失败", "timeout": "超时", "validation": "字幕"}
    assert isinstance(failure, GenerationFailure) and expected[kind] in failure.failure_reason
    assert "private" not in repr(failure) + caplog.text
    assert job.storage_key not in repr(failure) + caplog.text
    assert run_generation(job, **services) == "ignored"
    assert target.call_count == media.call_count == 1
    assert_empty(engine, tables)


@pytest.mark.parametrize("status", ["pending_review", "published"])
def test_never_regenerate_reviewed_video(engine, tables, job, services, media, status):
    with engine.begin() as db:
        db.execute(tables["videos"].update().values(video_status=status))
    assert run_generation(job, **services) == "ignored"
    media.assert_not_called()


def test_partial_existing_content_is_not_overwritten(engine, tables, job, services, media):
    with engine.begin() as db:
        db.execute(tables["subtitle_segments"].insert().values(
            segment_id=uuid4(), generation_task_id=job.task_id, video_id=job.video_id, sequence_no=1,
            text="已人工修改", version=2, confirmation="confirmed", start_seconds=0, end_seconds=1,
            updated_at=datetime.now(UTC),
        ))
    assert run_generation(job, **services) == "reconcile"
    media.assert_not_called()
    line, = rows(engine, tables["subtitle_segments"])
    assert (line.text, line.version, line.confirmation) == ("已人工修改", 2, "confirmed")
    assert not rows(engine, tables["chapters"])


def test_unavailable_task_tables_prevent_calls(engine, job, services, media):
    """在隔离库模拟缺失的内容表。不能外发，也不能自动建表。"""
    models.chapters.drop(engine)
    assert run_generation(job, **services) == "reconcile"
    assert not sa.inspect(engine).has_table("chapters")
    media.assert_not_called()
    services["asr"].transcribe.assert_not_called()
    services["llm"].generate_chapters.assert_not_called()


def test_missing_original_reports_safe_media_error(engine, tables, job, services):
    failure = run_generation(job, **services)
    assert isinstance(failure, GenerationFailure) and "原视频" in failure.failure_reason
    assert job.storage_key not in failure.failure_reason
    services["asr"].transcribe.assert_not_called()
    assert_empty(engine, tables)
