"""#9 视频文件校验、保存和失败清理。"""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
from subprocess import CompletedProcess
from threading import Barrier
from unittest.mock import Mock
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app import models, video_upload
from tests.support import add_course, add_user

# 单元测试由 ffprobe 的替身提供合成媒体元数据。
_SAMPLE = b"synthetic upload payload"


@pytest.fixture
def storage_settings(tmp_path, monkeypatch):
    settings = {"VIDEO_STORAGE_DIR": str(tmp_path / "media")}
    monkeypatch.setattr(video_upload, "load_settings", lambda: settings)
    return settings


@pytest.fixture
def mp4_probe(monkeypatch):
    metadata = {
        "format": {"tags": {"major_brand": "isom"}},
        "streams": [
            {
                "codec_type": "video", "codec_name": "h264", "nb_frames": "20", "nb_read_packets": "20",
                "disposition": {"attached_pic": 0},
            },
            {"codec_type": "audio", "codec_name": "aac", "nb_frames": "40", "nb_read_packets": "40"},
        ],
    }
    probe = Mock(return_value=CompletedProcess([], 0, json.dumps(metadata)))
    monkeypatch.setattr(video_upload.subprocess, "run", probe)
    return probe


def test_saves_valid_video_at_configured_limit(storage_settings, mp4_probe):
    course_id = uuid4()
    storage_settings["VIDEO_MAX_UPLOAD_BYTES"] = str(len(_SAMPLE))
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


def test_415_for_small_non_video_named_mp4(storage_settings, mp4_probe):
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


@pytest.mark.parametrize(
    ("major_brand", "video_codec", "audio_codec"),
    [("qt  ", "h264", "aac"), ("isom", "hevc", "aac"), ("isom", "h264", "opus")],
)
def test_415_for_unsupported_container_or_codecs(
    storage_settings, mp4_probe, major_brand, video_codec, audio_codec,
):
    metadata = json.loads(mp4_probe.return_value.stdout)
    metadata["format"]["tags"]["major_brand"] = major_brand
    metadata["streams"][0]["codec_name"] = video_codec
    metadata["streams"][1]["codec_name"] = audio_codec
    mp4_probe.return_value = CompletedProcess([], 0, json.dumps(metadata))

    with pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO(_SAMPLE))

    assert failure.value.status_code == 415
    assert not list(Path(storage_settings["VIDEO_STORAGE_DIR"]).iterdir())


@pytest.mark.parametrize(
    ("declared", "readable", "stderr"),
    [("40", "N/A", ""), ("40", "39", ""), ("40", "40", "partial file")],
)
def test_incomplete_media_removes_staging_file(storage_settings, mp4_probe, declared, readable, stderr):
    metadata = json.loads(mp4_probe.return_value.stdout)
    metadata["streams"][1].update(nb_frames=declared, nb_read_packets=readable)
    mp4_probe.return_value = CompletedProcess([], 0, json.dumps(metadata), stderr)

    with pytest.raises(video_upload.VideoUploadError) as failure:
        video_upload.save_video_upload(uuid4(), "lecture.mp4", BytesIO(_SAMPLE))

    assert failure.value.status_code == 415
    assert not list(Path(storage_settings["VIDEO_STORAGE_DIR"]).rglob("*.part"))
    assert not list(Path(storage_settings["VIDEO_STORAGE_DIR"]).rglob("*.mp4"))


def test_fragmented_mp4_can_have_readable_packets_without_declared_total(storage_settings, mp4_probe):
    metadata = json.loads(mp4_probe.return_value.stdout)
    for stream in metadata["streams"]:
        stream["nb_frames"] = "N/A"
    mp4_probe.return_value = CompletedProcess([], 0, json.dumps(metadata))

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
