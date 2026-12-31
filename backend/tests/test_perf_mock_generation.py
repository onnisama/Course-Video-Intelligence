"""#33 生成干扰对照。使用隔离 SQLite 和本地样片，不需要压测栈或真实 AI。"""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from shutil import which
from threading import Event
from types import SimpleNamespace
from uuid import UUID, uuid4
import wave

from fastapi.testclient import TestClient
import httpx
import pytest
import sqlalchemy as sa

from app import auth_routes, course_routes, generation_worker, models, processing_authorization
from app.main import create_app
from tests.support import add_course, add_user
from tests.test_course_routes import ORIGIN, sign_in

_MOCK_DIR = Path(__file__).resolve().parents[2] / "deploy" / "perf" / "mock"
_ENABLED = {"PERF_MOCK_GENERATION": "1", "PERF_MOCK_DELAY_SECONDS": "0"}
_EXTERNAL_SETTINGS = (
    "BAILIAN_API_KEY", "BAILIAN_WORKSPACE_ID", "TONGJI_AGI_API_KEY",
    "AURABOT_ORIGIN", "AURABOT_TOKEN", "AURABOT_DSH_COOKIE", "AURABOT_QQ_BINDINGS_PATH",
)


@pytest.fixture
def perf(monkeypatch):
    monkeypatch.syspath_prepend(str(_MOCK_DIR))
    import generation_load
    import mock_generation

    return mock_generation, generation_load


@pytest.mark.parametrize("overrides", [
    {"PERF_MOCK_GENERATION": "0"}, {"PERF_MOCK_DELAY_SECONDS": "-1"},
    {"PERF_MOCK_DELAY_SECONDS": "nan"}, {"PERF_MOCK_DELAY_SECONDS": "601"},
    {"PERF_MOCK_MAX_CONCURRENCY": "0"}, {"PERF_MOCK_MAX_CONCURRENCY": "5"},
])
def test_invalid_mock_configuration_fails_closed(perf, overrides):
    mock, _ = perf
    with pytest.raises(ValueError):
        mock.build_processor({**_ENABLED, **overrides})


@pytest.mark.parametrize("key,value", [
    ("POSTGRES_DB", "course_video"), ("PERF_MOCK_GENERATION", "0"),
    ("AUTH_COOKIE_NAME", "coursemind_session"), ("PERF_TEST_PASSWORD", ""),
    *((key, "external-fixture") for key in _EXTERNAL_SETTINGS),
])
def test_driver_requires_isolated_mock_stack(perf, monkeypatch, key, value):
    _, driver = perf
    for name in _EXTERNAL_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    for name, setting in {
        "PERF_MOCK_GENERATION": "1", "PERF_MOCK_PROCESSOR": "mock_generation:build_processor",
        "POSTGRES_HOST": "db", "POSTGRES_DB": "course_perf", "AUTH_COOKIE_NAME": "coursemind_perf_session",
        "PERF_TEST_PASSWORD": "fixture",
    }.items():
        monkeypatch.setenv(name, setting)
    driver.check_environment()
    monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError) as error:
        driver.check_environment()
    assert "external-fixture" not in str(error.value)


@pytest.mark.parametrize("last_status", [
    {"video_status": "draft", "generation": {"progress": "failed"}},
    {"video_status": "draft", "generation": {"progress": "processing"}},
    {"video_status": "pending_review", "generation": None},
    {"video_status": "draft"},
])
def test_driver_checks_entire_batch_before_first_submission(perf, last_status):
    _, driver = perf
    course = uuid4()
    path = f"/api/courses/{course}"
    title = "PERF33-生成干扰-batch"
    first, last = str(uuid4()), str(uuid4())
    checked = []

    def respond(request):
        assert request.method == "GET", "后续视频异常时，前面的新草稿也不能派发"
        if request.url.path == path:
            return httpx.Response(200, json={"title": title})
        if request.url.path == f"{path}/videos":
            return httpx.Response(200, json={"items": [
                {"video_id": video, "title": f"{title}-{i}", "video_status": "draft"}
                for i, video in enumerate((first, last))
            ]})
        checked.append(request.url.path)
        status = {"video_status": "draft", "generation": None} if len(checked) == 1 else last_status
        return httpx.Response(200, json=status)

    with httpx.Client(transport=httpx.MockTransport(respond), base_url=ORIGIN) as client:
        with pytest.raises(ValueError, match=last):
            driver.run(client, course, 1)
    assert checked == [f"{path}/videos/{video}/generation" for video in (first, last)]


@pytest.mark.parametrize("second_start,limit,ok,peak", [
    (4, 2, True, 2), (5, 1, True, 1), (6, 2, False, 1), (4, 1, False, 2),
])
def test_window_uses_only_actual_execution_times(perf, second_start, limit, ok, peak):
    from check_window import check_window

    first, second = str(uuid4()), str(uuid4())
    tasks = [{"task_id": task, "progress": "succeeded"} for task in (first, second)]
    generation = {"count": 2, "tasks": tasks, "max_concurrency": limit}
    summary = {"meta": {"started_at_utc": "2026-12-30T00:00:01Z", "finished_at_utc": "2026-12-30T00:00:09Z"}}

    def slot(task, start, end):
        return (f"perf33 task={task} start=2026-12-30T00:00:0{start}+00:00 "
                f"end=2026-12-30T00:00:0{end}+00:00 elapsed_s={end-start}\n")

    log = slot(first, 0, 5) + slot(uuid4(), 0, 9)  # 无关任务不得填补本轮的空档。
    with pytest.raises(ValueError, match="缺少"):
        check_window(generation, summary, log)
    result = check_window(generation, summary, log + slot(second, second_start, 9))
    assert result["passed"] is ok
    assert result["peak_concurrency"] == peak
    assert bool(result["gaps"]) == (second_start > 5)


@pytest.fixture
def window_data(perf):
    task = {"task_id": str(uuid4()), "progress": "succeeded"}
    generation = {"count": 1, "tasks": [task], "max_concurrency": 1}
    summary = {"meta": {"started_at_utc": "2026-12-30T00:00:01Z", "finished_at_utc": "2026-12-30T00:00:09Z"}}
    log = (f"perf33 task={task['task_id']} start=2026-12-30T08:00:00+08:00 "
           "end=2026-12-30T08:00:10+08:00 elapsed_s=10\n")
    return generation, summary, log


def test_window_ignores_noise_but_requires_matching_slot(window_data):
    from check_window import check_window

    generation, summary, log = window_data
    noise = "perf33 task=bad-id start=? end=? elapsed_s=?\n"
    assert check_window(generation, summary, noise + log)["passed"]
    with pytest.raises(ValueError, match="缺少"):
        check_window(generation, summary, noise)
    with pytest.raises(ValueError, match="重复"):
        check_window(generation, summary, log + log)


@pytest.mark.parametrize("count,rows", [(1, 2), (2, 2), (2, 1)])
def test_window_rejects_duplicate_or_miscounted_tasks(window_data, count, rows):
    from check_window import check_window

    generation, summary, log = window_data
    generation["tasks"] *= rows
    generation["count"] = count
    with pytest.raises(ValueError):
        check_window(generation, summary, log)


@pytest.mark.parametrize("progress", ["failed", "processing", None])
def test_window_requires_successful_tasks(window_data, progress):
    from check_window import check_window

    generation, summary, log = window_data
    task = generation["tasks"][0]
    if progress is None:
        del task["progress"]
    else:
        task["progress"] = progress
    with pytest.raises(ValueError, match="成功"):
        check_window(generation, summary, log)


@pytest.mark.parametrize("field", ["started_at_utc", "finished_at_utc", "start", "end"])
def test_window_rejects_timestamps_without_timezone(window_data, field):
    from check_window import check_window

    generation, summary, log = window_data
    if field in summary["meta"]:
        summary["meta"][field] = summary["meta"][field].removesuffix("Z")
    else:
        time = "08:00:00" if field == "start" else "08:00:10"
        log = log.replace(f"{time}+08:00", time)
    with pytest.raises(ValueError, match="时区"):
        check_window(generation, summary, log)


def test_audio_timing_preserves_fraction_and_rechecks(perf):
    mock, _ = perf
    audio = BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(2 * 162000))
    rechecks = []
    audio.seek(0)
    lines = mock._LocalServices(0).transcribe_stream(audio, recheck=lambda: rechecks.append(True))
    assert rechecks == [True]
    assert [(s["start_seconds"], s["end_seconds"]) for s in lines] == [(0, 10), (10, 10.125)]
    with pytest.raises(ValueError, match="未完整"):
        mock._LocalServices(0).transcribe_stream(BytesIO(audio.getvalue()[:-1]), recheck=lambda: None)


def test_processor_limits_concurrent_extractions(perf, monkeypatch):
    mock, _ = perf
    first, release, second, submitted = Event(), Event(), Event(), Event()

    def process(request, **kwargs):
        if request == one:
            first.set()
            assert release.wait(5)
        else:
            second.set()
        return "ignored"

    monkeypatch.setattr(mock, "run_generation", process)
    handler = mock.build_processor(_ENABLED)
    one, two = (SimpleNamespace(task_id=uuid4()) for _ in range(2))

    def submit_second():
        submitted.set()
        return handler(two, engine=None, check_send=None)

    with ThreadPoolExecutor(max_workers=2) as workers:
        a = workers.submit(handler, one, engine=None, check_send=None)
        assert first.wait(5)
        b = workers.submit(submit_second)
        try:
            assert submitted.wait(5)
            assert not second.wait(0.1)
        finally:
            release.set()
        assert a.result() == b.result() == "ignored"
        assert second.is_set()


@pytest.fixture
def teacher_stack(engine, monkeypatch, tmp_path, perf):
    mock, driver = perf
    teacher = add_user(engine, "perf33", can_create_course=True)
    monkeypatch.setattr(auth_routes, "_auth_engine", lambda: engine)
    monkeypatch.setattr(course_routes, "_course_engine", lambda: engine)
    monkeypatch.setattr(generation_worker, "get_engine", lambda: engine)
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    monkeypatch.delenv("FFPROBE_PATH", raising=False)
    monkeypatch.delenv("FFMPEG_PATH", raising=False)
    processor = mock.build_processor({**_ENABLED, "PERF_MOCK_DELAY_SECONDS": "10"})
    with TestClient(create_app(generation_processor=processor), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        sign_in(client, engine, teacher)
        yield client, teacher, driver


def test_driver_rejects_search_course(teacher_stack, engine):
    client, teacher, driver = teacher_stack
    with pytest.raises(ValueError, match="非生成干扰"):
        driver.run(client, add_course(engine, teacher), 1)
    with engine.connect() as db:
        assert not db.scalar(sa.select(sa.exists().where(models.generation_tasks.c.attempt_no == 1)))


@pytest.mark.skipif(not (which("ffprobe") and which("ffmpeg")), reason="需要 FFmpeg 和 FFprobe")
def test_real_upload_dispatch_and_review(teacher_stack, perf, monkeypatch):
    client, _, driver = teacher_stack
    mock, _ = perf
    waits = []
    monkeypatch.setattr(mock, "sleep", waits.append)
    # 跨过 50 条字幕的校正批次边界，末段只有 1 秒。
    course = UUID(driver.prepare(client, count=1, seconds=501)["course_id"])
    result = driver.run(client, course, 1)
    task, = result["tasks"]
    assert task["progress"] == "succeeded" and task["video_status"] == "pending_review"
    assert (task["segments"], task["chapters"]) == (51, 2)
    assert waits == [6, 2, 2]
    with pytest.raises(ValueError, match="草稿"):
        driver.run(client, course, 1)


@pytest.mark.skipif(not (which("ffprobe") and which("ffmpeg")), reason="需要 FFmpeg 和 FFprobe")
def test_revocation_during_asr_stops_writes(teacher_stack, perf, engine, monkeypatch):
    client, teacher, driver = teacher_stack
    mock, _ = perf
    course = UUID(driver.prepare(client, count=1, seconds=12)["course_id"])
    with engine.connect() as db:
        video = db.scalar(sa.select(models.videos.c.video_id).where(models.videos.c.course_id == course))

    def revoke(seconds):
        assert seconds == 6
        processing_authorization.revoke_authorization(engine, course, video, teacher.id)

    monkeypatch.setattr(mock, "sleep", revoke)
    with pytest.raises(RuntimeError, match="未成功进入待审核"):
        driver.run(client, course, 1)
    with pytest.raises(ValueError, match=str(video)):
        driver.run(client, course, 1)
    with engine.connect() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(models.generation_tasks)) == 1
        assert db.scalar(sa.select(models.generation_tasks.c.progress)) == "failed"
        assert db.scalar(sa.select(models.videos.c.video_status)) == "draft"
        for table in (models.subtitle_segments, models.chapters):
            assert db.scalar(sa.select(sa.func.count()).select_from(table)) == 0
