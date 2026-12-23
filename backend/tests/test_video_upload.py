"""#9 视频文件校验、保存和失败清理。"""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from threading import Barrier, BoundedSemaphore
from unittest.mock import Mock
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app import models, video_upload, videos
from tests.support import add_course, add_user, mp4_probe_report

# 单元测试用替身模拟探测和解码。真实样片见 test_mp4_packets.py。
_SAMPLE = b"synthetic upload payload"


@pytest.fixture
def storage_settings(tmp_path, monkeypatch):
    settings = {"VIDEO_STORAGE_DIR": str(tmp_path / "media")}
    monkeypatch.setattr(video_upload, "load_settings", lambda: settings)
    return settings


@pytest.fixture
def decoder():
    return Mock(return_value=CompletedProcess([], 0))


@pytest.fixture
def mp4_probe(monkeypatch, decoder):
    probe = Mock(return_value=CompletedProcess([], 0, mp4_probe_report()))

    def write_probe_report(command, *, stdout, stderr, **kwargs):
        if "-show_packets" not in command:
            return decoder(command, stdout=stdout, stderr=stderr, **kwargs)
        result = probe(command, **kwargs)
        stdout.write(result.stdout)
        if result.stderr:
            stderr.write(result.stderr)
        return result

    monkeypatch.setattr(video_upload.subprocess, "run", write_probe_report)
    return probe


def test_saves_valid_video_at_configured_limit(storage_settings, mp4_probe, decoder):
    course_id = uuid4()
    storage_settings["VIDEO_MAX_UPLOAD_BYTES"] = str(len(_SAMPLE))
    storage_settings["FFMPEG_PATH"] = "custom-ffmpeg"
    video = video_upload.save_video_upload(course_id, "课程录像.MP4", BytesIO(_SAMPLE))

    root = Path(storage_settings["VIDEO_STORAGE_DIR"])
    target = root / video.storage_key
    assert target.read_bytes() == _SAMPLE
    assert video.storage_key == f"{course_id}/{video.video_id}.mp4"
    assert video.original_filename == "课程录像.MP4"
    assert video.size_bytes == len(_SAMPLE)
    assert video.media_type == "video/mp4"
    assert [path for path in root.rglob("*") if path.is_file()] == [target]
    mp4_probe.assert_called_once()
    decoder.assert_called_once()
    command = decoder.call_args.args[0]
    assert command[0] == "custom-ffmpeg"
    assert command[command.index("-i") + 1] == mp4_probe.call_args.args[0][-1]
    assert [command[i + 1] for i, arg in enumerate(command) if arg == "-map"] == ["0:V", "0:a"]
    assert 0 < decoder.call_args.kwargs["timeout"] <= 300


def test_415_for_small_non_video_named_mp4(storage_settings, mp4_probe, decoder):
    storage_settings["VIDEO_MAX_UPLOAD_BYTES"] = "256"
    mp4_probe.return_value = CompletedProcess([], 1, "")

    with pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO(b"plain text"))

    assert failure.value.status_code == 415
    assert failure.value.detail == {
        "code": "UNSUPPORTED_VIDEO_FORMAT",
        "supported_formats": ["MP4（H.264 视频、AAC 音频）"],
    }
    assert not list(Path(storage_settings["VIDEO_STORAGE_DIR"]).iterdir())
    mp4_probe.assert_called_once()
    decoder.assert_not_called()


@pytest.mark.parametrize("error", [FileNotFoundError(), TimeoutExpired("ffmpeg", 300)])
def test_decoder_unavailable_or_timeout_cleans_file_and_releases_slot(
    storage_settings, mp4_probe, decoder, error, monkeypatch,
):
    monkeypatch.setattr(video_upload, "_MEDIA_CHECK_SLOTS", BoundedSemaphore(1))
    decoder.side_effect = error
    with pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO(_SAMPLE))

    assert failure.value.status_code == 503
    assert failure.value.detail == {"code": "VIDEO_SERVICE_UNAVAILABLE"}
    assert not list(Path(storage_settings["VIDEO_STORAGE_DIR"]).iterdir())
    decoder.side_effect = None
    saved = video_upload.save_video_upload(uuid4(), "retry.mp4", BytesIO(_SAMPLE))
    assert saved.storage_path.read_bytes() == _SAMPLE


def test_busy_checks_do_not_start_more_processes_or_keep_file(storage_settings, mp4_probe, decoder, monkeypatch):
    slots = BoundedSemaphore(1)
    monkeypatch.setattr(video_upload, "_MEDIA_CHECK_SLOTS", slots)
    with slots, pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO(_SAMPLE))

    assert failure.value.status_code == 503
    assert not list(Path(storage_settings["VIDEO_STORAGE_DIR"]).iterdir())
    mp4_probe.assert_not_called()
    decoder.assert_not_called()


@pytest.mark.parametrize(
    ("major_brand", "video_codec", "audio_codec"),
    [("qt  ", "h264", "aac"), ("isom", "hevc", "aac"), ("isom", "h264", "opus")],
)
def test_415_for_unsupported_container_or_codecs(
    storage_settings, mp4_probe, major_brand, video_codec, audio_codec,
):
    report = mp4_probe_report(brand=major_brand, video_codec=video_codec, audio_codec=audio_codec)
    mp4_probe.return_value = CompletedProcess([], 0, report)

    with pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO(_SAMPLE))

    assert failure.value.status_code == 415
    assert not list(Path(storage_settings["VIDEO_STORAGE_DIR"]).iterdir())


@pytest.mark.parametrize(
    ("readable", "stderr"),
    [
        ("N/A", ""), ("39", ""), ("40", "partial file"),
        ("40", "[warning] metadata ignored\n[error] partial file\n"),
        ("40", "[warning] metadata ignored\n[warning] Packet corrupt (stream = 1, dts = 23).\n"),
    ],
)
def test_incomplete_media_removes_staging_file(storage_settings, mp4_probe, readable, stderr):
    report = mp4_probe_report(audio_readable=readable)
    mp4_probe.return_value = CompletedProcess([], 0, report, stderr)

    with pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO(_SAMPLE))

    assert failure.value.status_code == 415
    assert not list(Path(storage_settings["VIDEO_STORAGE_DIR"]).rglob("*.part"))
    assert not list(Path(storage_settings["VIDEO_STORAGE_DIR"]).rglob("*.mp4"))


def test_unrelated_probe_warning_does_not_reject_valid_media(storage_settings, mp4_probe):
    warning = "[mov,mp4,m4a,3gp,3g2,mj2 @ 0x123] [warning] Unknown cover type: 0x1.\n"
    mp4_probe.return_value = CompletedProcess([], 0, mp4_probe_report(), warning)

    video = video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO(_SAMPLE))

    assert video.storage_path.read_bytes() == _SAMPLE


def test_fragmented_mp4_can_have_readable_packets_without_declared_total(storage_settings, mp4_probe):
    report = mp4_probe_report(fragmented=True)
    mp4_probe.return_value = CompletedProcess([], 0, report)

    video = video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO(_SAMPLE))

    assert video.storage_path.read_bytes() == _SAMPLE


def test_concurrent_uploads_with_same_key_keep_one_record_and_file(file_engine, storage_settings, mp4_probe, monkeypatch):
    teacher = add_user(file_engine, "upload-race-teacher", can_create_course=True)
    course_id = add_course(file_engine, teacher)
    after_file_saved = Barrier(2)
    save_file = video_upload.save_video_upload

    def save_before_insert(*args):
        saved = save_file(*args)
        after_file_saved.wait(timeout=10)
        return saved

    monkeypatch.setattr(video_upload, "save_video_upload", save_before_insert)

    def upload_once():
        return video_upload.save_course_video(
            file_engine, course_id, teacher.id, original_filename="lecture.mp4",
            source=BytesIO(_SAMPLE), title="并发上传", idempotency_key="same-upload",
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(upload_once)
        second = executor.submit(upload_once)
        assert first.result(timeout=15)["video_id"] == second.result(timeout=15)["video_id"]

    with file_engine.connect() as connection:
        row = connection.execute(sa.select(models.videos)).mappings().one()
    directory = Path(storage_settings["VIDEO_STORAGE_DIR"])
    assert [path for path in directory.rglob("*") if path.is_file()] == [directory / row["storage_key"]]


def test_413_for_supported_sample_over_configured_limit(storage_settings, mp4_probe):
    limit = len(_SAMPLE) - 1
    storage_settings["VIDEO_MAX_UPLOAD_BYTES"] = str(limit)

    with pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO(_SAMPLE))

    assert failure.value.status_code == 413
    assert failure.value.detail == {"code": "VIDEO_TOO_LARGE", "max_size_bytes": limit}
    assert not list(Path(storage_settings["VIDEO_STORAGE_DIR"]).iterdir())
    mp4_probe.assert_not_called()


def test_empty_video_is_422_and_cleans_temporary_file(storage_settings, mp4_probe):
    with pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO())

    assert failure.value.status_code == 422
    assert not list(Path(storage_settings["VIDEO_STORAGE_DIR"]).iterdir())
    mp4_probe.assert_not_called()


def test_refuses_a_path_as_the_original_filename(storage_settings, mp4_probe):
    with pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_video_upload(uuid4(), "recordings/lecture.mp4", BytesIO(_SAMPLE))

    assert failure.value.status_code == 422
    assert not Path(storage_settings["VIDEO_STORAGE_DIR"]).exists()
    mp4_probe.assert_not_called()


def test_move_failure_is_503_and_cleans_temporary_file(storage_settings, mp4_probe, monkeypatch):
    def refuse_move(temporary_file, target):
        assert temporary_file.read_bytes() == _SAMPLE
        raise OSError("simulated storage failure")

    monkeypatch.setattr(Path, "replace", refuse_move)
    with pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO(_SAMPLE))

    assert failure.value.status_code == 503
    assert failure.value.detail == {"code": "VIDEO_SERVICE_UNAVAILABLE"}
    assert not any(path.is_file() for path in Path(storage_settings["VIDEO_STORAGE_DIR"]).rglob("*"))


def test_missing_probe_is_503_and_cleans_temporary_file(storage_settings, mp4_probe):
    mp4_probe.side_effect = FileNotFoundError
    with pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO(_SAMPLE))

    assert failure.value.status_code == 503
    assert not list(Path(storage_settings["VIDEO_STORAGE_DIR"]).iterdir())


@pytest.mark.parametrize("limit", ["0", "not-a-size"])
def test_invalid_size_configuration_is_503(storage_settings, mp4_probe, limit):
    storage_settings["VIDEO_MAX_UPLOAD_BYTES"] = limit

    with pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO(_SAMPLE))

    assert failure.value.status_code == 503
    assert not Path(storage_settings["VIDEO_STORAGE_DIR"]).exists()
    mp4_probe.assert_not_called()


@pytest.mark.parametrize(("title", "idempotency_key"), [("bad\x00title", None), ("正常标题", "bad\x00key")])
def test_save_course_video_rejects_nul_before_db_or_storage(storage_settings, mp4_probe, title, idempotency_key):
    engine = Mock()
    engine.connect.side_effect = AssertionError("不应在参数校验失败前访问数据库")
    engine.begin.side_effect = AssertionError("不应在参数校验失败前访问数据库")

    with pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_course_video(
            engine, uuid4(), uuid4(),
            original_filename="lecture.mp4", source=BytesIO(_SAMPLE), title=title, idempotency_key=idempotency_key,
        )

    assert failure.value.status_code == 422
    assert failure.value.detail == {"code": "INVALID_REQUEST"}
    assert not Path(storage_settings["VIDEO_STORAGE_DIR"]).exists()
    mp4_probe.assert_not_called()


def test_find_upload_receipt_ignores_nul_idempotency_key_without_db():
    engine = Mock()
    engine.connect.side_effect = AssertionError("不应在幂等键含 NUL 时查询数据库")

    assert videos.find_upload_receipt(engine, uuid4(), uuid4(), "bad\x00key") is None
