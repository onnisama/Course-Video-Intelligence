"""#86 · FR-VID-05/FR-CRS-06。独立于任务派发和数据库的生成验收。"""

from dataclasses import replace
from decimal import Decimal
import json
from pathlib import Path
from shutil import which
import subprocess
import tempfile
from unittest.mock import Mock, call
from uuid import uuid4
import wave

import pytest

from app import media_tools, video_generation
from app.video_generation import GenerationError, GenerationRequest, generate_content
from tests.generation_sample import SampleASR, SampleLLM, make_sample


needs_ffmpeg = pytest.mark.skipif(not (which("ffprobe") and which("ffmpeg")), reason="需要 FFmpeg 和 FFprobe")


@pytest.fixture
def job(tmp_path, monkeypatch):
    course_id, video_id = uuid4(), uuid4()
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    monkeypatch.delenv("FFPROBE_PATH", raising=False)
    monkeypatch.delenv("FFMPEG_PATH", raising=False)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    yield GenerationRequest(
        task_id=uuid4(), video_id=video_id, course_id=course_id, attempt_no=1,
        storage_key=f"{course_id}/{video_id}.mp4", authorization_id=uuid4(), services=("asr", "llm"),
    )
    assert not list(scratch.iterdir()), "处理结束后应清除临时音频和任务目录"


def line(start=0, end=5, text="字幕"):
    return {"text": text, "start_seconds": start, "end_seconds": end}


def section(first=1, last=1, title="章节", summary="摘要"):
    return {"title": title, "summary": summary, "first_sequence_no": first, "last_sequence_no": last}


@pytest.fixture
def services():
    asr, llm = Mock(spec=SampleASR), Mock(spec=SampleLLM)
    asr.transcribe.return_value = [line()]
    llm.generate_chapters.return_value = [section()]
    return {"check_send": Mock(return_value=None), "asr": asr, "llm": llm}


@pytest.fixture
def source(tmp_path, job):
    path = tmp_path / job.storage_key
    path.parent.mkdir()
    path.write_bytes(b"synthetic test video")
    yield path
    assert path.read_bytes() == b"synthetic test video"


@pytest.fixture
def extracted(source, monkeypatch):
    def extract(original, destination):
        assert original == source
        destination.write_bytes(b"placeholder audio")
        return media_tools.AudioTiming(Decimal(12), Decimal(0))

    monkeypatch.setattr(video_generation, "extract_audio", extract)


@needs_ffmpeg
def test_generate_12s_sample(job, tmp_path):
    """C-01 真实媒体工具，固定识别结果，校验两次发送的顺序和数据范围。"""
    source = tmp_path / job.storage_key
    make_sample(source)
    original = source.read_bytes()
    events = []

    def check_send(request, service, category):
        assert request == job
        events.append((service, category))

    class ASR(SampleASR):
        def transcribe(self, audio):
            events.append("asr")
            return super().transcribe(audio)

    class LLM(SampleLLM):
        def generate_chapters(self, numbered_text):
            assert not list((tmp_path / "scratch").iterdir())
            events.append("llm")
            return super().generate_chapters(numbered_text)

    batch = generate_content(job, check_send=check_send, asr=ASR(), llm=LLM())
    assert events == [("asr", "audio"), "asr", ("llm", "subtitle_text"), "llm"]
    assert (batch.result_batch_id, batch.video_id) == (job.task_id, job.video_id)
    assert batch.duration_seconds == 12
    assert [(s.sequence_no, s.start_seconds, s.end_seconds) for s in batch.subtitle_segments] == [
        (1, 0, 5), (2, 5, 12),
    ]
    chapter, = batch.chapters
    assert (chapter.sequence_no, chapter.start_seconds, chapter.end_seconds) == (1, 0, 12)
    assert (chapter.title, chapter.summary) == ("软件测试与边界值", "介绍软件测试的目的，并引出边界值测试。")
    assert source.read_bytes() == original


@needs_ffmpeg
def test_translate_delayed_audio_to_original_timeline(job, tmp_path, services):
    make_sample(tmp_path / job.storage_key, audio_delay=2)
    result = generate_content(job, **services)
    segment, = result.subtitle_segments
    chapter, = result.chapters
    # AAC 编码预留约 1 帧，首个有效包在 2 秒附近。
    assert abs(segment.start_seconds - 2) < Decimal("0.05")
    assert segment.end_seconds - segment.start_seconds == 5
    assert (chapter.start_seconds, chapter.end_seconds) == (segment.start_seconds, segment.end_seconds)


@needs_ffmpeg
@pytest.mark.parametrize("delay", [0, 2])
def test_last_audio_sample_fits_video_timeline(job, tmp_path, services, delay):
    """用实际 WAV 末尾作为识别终点，覆盖 AAC 尾帧和音轨延迟。"""
    make_sample(tmp_path / job.storage_key, audio_delay=delay)

    def transcribe(audio):
        with wave.open(audio, "rb") as wav:
            assert wav.getframerate() == 16000
            return [line(end=wav.getnframes() / wav.getframerate())]

    services["asr"].transcribe.side_effect = transcribe
    batch = generate_content(job, **services)
    segment, = batch.subtitle_segments
    assert abs(segment.start_seconds - delay) < Decimal("0.05")
    assert 0 <= batch.duration_seconds - segment.end_seconds < Decimal("0.05")
    assert batch.chapters[0].end_seconds == segment.end_seconds
    if delay == 0:
        assert segment.end_seconds == batch.duration_seconds == 12


@needs_ffmpeg
def test_video_without_audio_stops_before_sending(job, tmp_path, services):
    source = tmp_path / job.storage_key
    make_sample(source, audio_delay=None)
    with pytest.raises(GenerationError, match="缺少音轨"):
        generate_content(job, **services)
    assert source.exists()
    services["check_send"].assert_not_called()
    services["asr"].transcribe.assert_not_called()
    services["llm"].generate_chapters.assert_not_called()


def test_unavailable_video_is_not_sent(job, services):
    with pytest.raises(GenerationError) as failure:
        generate_content(job, **services)
    assert failure.value.kind == "media"
    assert job.storage_key not in str(failure.value)
    services["check_send"].assert_not_called()
    services["asr"].transcribe.assert_not_called()
    services["llm"].generate_chapters.assert_not_called()


def test_missing_service_stops_before_reading(job, services):
    with pytest.raises(GenerationError, match="同时授权"):
        generate_content(replace(job, services=("asr",)), **services)
    services["check_send"].assert_not_called()


@pytest.mark.parametrize("deny_at", ["asr", "llm"])
def test_recheck_authorization_for_each_send(job, services, extracted, deny_at):
    """C-02 首次发送前拒绝，或语音识别完成后撤销授权。"""
    checks = services["check_send"]
    checks.side_effect = [PermissionError()] if deny_at == "asr" else [None, PermissionError()]
    with pytest.raises(GenerationError) as failure:
        generate_content(job, **services)
    assert failure.value.kind == "authorization"
    expected = [call(job, "asr", "audio")]
    if deny_at == "llm":
        expected.append(call(job, "llm", "subtitle_text"))
    assert checks.call_args_list == expected
    assert services["asr"].transcribe.call_count == (1 if deny_at == "llm" else 0)
    services["llm"].generate_chapters.assert_not_called()


@pytest.mark.parametrize("result", [False, RuntimeError("unavailable")])
def test_authorization_must_succeed(job, services, extracted, result):
    services["check_send"].side_effect = [result]
    with pytest.raises(GenerationError) as failure:
        generate_content(job, **services)
    assert failure.value.kind == "authorization"
    services["asr"].transcribe.assert_not_called()
    services["llm"].generate_chapters.assert_not_called()


@pytest.mark.parametrize("stage", ["asr", "llm"])
@pytest.mark.parametrize("error", [TimeoutError("private details"), RuntimeError("429 private details")])
def test_provider_failure_stops_and_hides_diagnostics(job, services, extracted, stage, error, caplog):
    target = services["asr"].transcribe if stage == "asr" else services["llm"].generate_chapters
    target.side_effect = error
    with pytest.raises(GenerationError) as failure:
        generate_content(job, **services)
    assert failure.value.kind == ("timeout" if isinstance(error, TimeoutError) else stage)
    assert_provider_warning(caplog, job, stage, failure.value.kind)
    assert "private details" not in str(failure.value) + caplog.text
    assert services["asr"].transcribe.call_args.args[0].closed
    if stage == "asr":
        services["llm"].generate_chapters.assert_not_called()


def assert_provider_warning(caplog, job, stage, kind):
    warning, = [r for r in caplog.records if r.name == video_generation.__name__]
    assert warning.levelname == "WARNING" and warning.exc_info is None
    assert f"task_id={job.task_id}" in warning.message
    assert f"service={stage}" in warning.message and f"kind={kind}" in warning.message
    assert "elapsed_ms=" in warning.message
    assert job.storage_key not in warning.message


@pytest.mark.parametrize("field", ["text", "title", "summary"])
def test_nul_in_provider_output_rejects_batch_without_logging_content(job, services, extracted, field, caplog):
    stage = "asr" if field == "text" else "llm"
    response = services["asr"].transcribe if stage == "asr" else services["llm"].generate_chapters
    response.return_value[0][field] = "private\x00content"
    with pytest.raises(GenerationError) as failure:
        generate_content(job, **services)
    assert failure.value.kind == "validation"
    assert_provider_warning(caplog, job, stage, "validation")
    assert "private" not in str(failure.value) + caplog.text
    if stage == "asr":
        services["llm"].generate_chapters.assert_not_called()
        services["check_send"].assert_called_once_with(job, "asr", "audio")


def test_overlap_sort_trim_and_limits(job, services, extracted):
    """按起点稳定排序，重叠字幕不丢失，章节终点取整个区间最晚的终点。"""
    services["asr"].transcribe.return_value = [line(4, 5, "乙"), line(2, 9, " 甲 "), line(4, 6, "丙")]
    services["llm"].generate_chapters.return_value = [
        section(3, 3), section(1, 2, " " + "题" * 200, "摘" * 2000 + " "),
    ]
    batch = generate_content(job, **services)
    services["llm"].generate_chapters.assert_called_once_with([
        {"sequence_no": 1, "text": "甲"}, {"sequence_no": 2, "text": "乙"}, {"sequence_no": 3, "text": "丙"},
    ])
    assert [(c.sequence_no, c.start_seconds, c.end_seconds) for c in batch.chapters] == [(1, 2, 9), (2, 4, 6)]
    assert batch.chapters[0].title == "题" * 200
    assert batch.chapters[0].summary == "摘" * 2000


@pytest.mark.parametrize("raw", [
    None, [], {}, [line(), {}], [line(text="  ")], [line(-1)], [line(3, 3)], [line(9, 7)],
    [line(0, 12.01)], [line(float("nan"))], [line(0, float("inf"))], [line(False, 1)], [line("0", 1)],
])
def test_invalid_transcript_skips_llm(job, services, extracted, raw):
    services["asr"].transcribe.return_value = raw
    with pytest.raises(GenerationError) as failure:
        generate_content(job, **services)
    assert failure.value.kind == "validation"
    services["llm"].generate_chapters.assert_not_called()
    services["check_send"].assert_called_once_with(job, "asr", "audio")


@pytest.mark.parametrize("raw", [
    None, [], {}, [section(), {}], [section(title=" ")], [section(summary="\n")], [section(title="题" * 201)],
    [section(summary="摘" * 2001)], [section(0)], [section(2, 1)], [section(1, 3)], [section(True)],
    [section(1.0)], [section("1")], [section() | {"end_seconds": 50}],
])
def test_invalid_chapter_rejects_whole_batch(job, services, extracted, raw):
    services["asr"].transcribe.return_value = [line(), line(5, 12)]
    services["llm"].generate_chapters.return_value = raw
    with pytest.raises(GenerationError) as failure:
        generate_content(job, **services)
    assert failure.value.kind == "validation"


def test_timing_ignores_streams_without_codec_type():
    report = {
        "format": {"start_time": "3", "duration": "12"},
        "streams": [{}, {"codec_type": "video"}, {}, {"codec_type": "audio", "start_time": "3.25"}],
    }
    assert media_tools._read_timing(json.dumps(report).encode()) == media_tools.AudioTiming(
        Decimal(12), Decimal("0.25"),
    )


@pytest.mark.parametrize("fault", [
    "probe-error", "probe-timeout", "bad-json", "zero-duration", "negative-duration", "nan-duration",
    "infinite-duration", "missing-start", "bad-offset", "negative-offset", "at-end", "sub-sample",
    "decode-error", "decode-diagnostic", "decode-timeout", "missing-tool", "invalid-wave", "empty-wave",
])
def test_media_failure_never_calls_providers(job, services, source, monkeypatch, fault):
    """包括程序已经生成部分文件才失败、或仅输出错误诊断的情况。"""
    monkeypatch.setenv("FFPROBE_PATH", "probe-test")
    monkeypatch.setenv("FFMPEG_PATH", "decoder-test")
    durations = {"zero-duration": "0", "negative-duration": "-1", "nan-duration": "NaN", "infinite-duration": "inf"}
    report = {
        "format": {"start_time": "0", "duration": durations.get(fault, "12")},
        "streams": [{"codec_type": "video"}, {"codec_type": "audio", "start_time": "0"}],
    }
    if fault == "missing-start":
        del report["streams"][1]["start_time"]
    if fault == "bad-offset":
        report["streams"][1]["start_time"] = "NaN"
    offsets = {"negative-offset": "0.9", "at-end": "13", "sub-sample": "12.99999"}
    if fault in offsets:
        report["format"]["start_time"] = "1"
        report["streams"][1]["start_time"] = offsets[fault]

    def run(cmd, *, timeout, stderr, **kwargs):
        assert cmd[cmd.index("-i") + 1] == str(source)
        assert cmd[cmd.index("-protocol_whitelist") + 1] == "file"
        if cmd[0] == "probe-test":
            if fault == "missing-tool":
                raise FileNotFoundError("private tool path")
            if fault == "probe-timeout":
                raise subprocess.TimeoutExpired(cmd, timeout)
            raw = b"?" if fault == "bad-json" else json.dumps(report).encode()
            return subprocess.CompletedProcess(cmd, int(fault == "probe-error"), stdout=raw)

        assert cmd[0] == "decoder-test"
        assert fault not in offsets
        assert cmd.index("-threads") < cmd.index("-i")
        assert cmd[cmd.index("-threads") + 1] == "1"
        destination = Path(cmd[-1])
        destination.write_bytes(b"incomplete output")
        if fault == "decode-timeout":
            raise subprocess.TimeoutExpired(cmd, timeout)
        if fault == "decode-diagnostic":
            stderr.write(b"private decoder details")
        if fault == "empty-wave":
            with wave.open(str(destination), "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", ""))
        return subprocess.CompletedProcess(cmd, int(fault == "decode-error"))

    monkeypatch.setattr(media_tools.subprocess, "run", run)
    with pytest.raises(GenerationError) as failure:
        generate_content(job, **services)
    assert failure.value.kind == ("timeout" if fault.endswith("-timeout") else "media")
    assert "private" not in str(failure.value) and str(source) not in str(failure.value)
    if fault == "empty-wave":
        assert "音频为空" in str(failure.value)
    if fault == "decode-diagnostic":
        assert "音频提取失败" in str(failure.value)
    services["check_send"].assert_not_called()
    services["asr"].transcribe.assert_not_called()
    services["llm"].generate_chapters.assert_not_called()


def test_adjusted_end_time_must_fit_video(job, services, source, monkeypatch):
    def extract(original, destination):
        destination.write_bytes(b"audio")
        return media_tools.AudioTiming(Decimal("0.3"), Decimal("0.1"))

    monkeypatch.setattr(video_generation, "extract_audio", extract)
    services["asr"].transcribe.return_value = [line(0, 0.2)]
    batch = generate_content(job, **services)
    assert batch.chapters[0].end_seconds == Decimal("0.3")

    services["asr"].transcribe.return_value = [line(0, 0.21)]
    with pytest.raises(GenerationError, match="超出视频时长"):
        generate_content(job, **services)
    assert services["llm"].generate_chapters.call_count == 1
