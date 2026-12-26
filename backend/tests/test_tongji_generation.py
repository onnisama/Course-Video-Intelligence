"""#86 用本地流式转写替身和 HTTP Mock 核对校正、分章、授权及错误处理。"""

from decimal import Decimal
import json
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call
from uuid import uuid4

import httpx
import pytest

from app import video_generation as generation
from app.generation_providers import configured_processor
from app.media_tools import AudioTiming
from app.tongji_generation import DEEPSEEK, TongjiServices
from tests.bailian_sample import SETTINGS


@pytest.mark.parametrize("settings", [
    {}, {"TONGJI_AGI_API_KEY": "fixture-only"}, {"GENERATION_PROVIDER": "tongji"},
    {**SETTINGS, "TONGJI_AGI_API_KEY": "  "}, {**SETTINGS, "TONGJI_AGI_API_KEY": "bad\nfixture"},
])
def test_disabled_by_default_or_invalid_key(settings):
    assert configured_processor(settings) is None


@pytest.mark.parametrize("value", ["0", "-1", "abc", "1801"])
def test_invalid_timeout(value):
    with pytest.raises(ValueError, match="DEEPSEEK_TIMEOUT_SECONDS"):
        configured_processor({**SETTINGS, "DEEPSEEK_TIMEOUT_SECONDS": value})


@pytest.fixture
def job(tmp_path, monkeypatch):
    course_id, video_id = uuid4(), uuid4()
    path = tmp_path / str(course_id) / f"{video_id}.mp4"
    path.parent.mkdir()
    path.write_bytes(b"original")
    monkeypatch.setenv("VIDEO_STORAGE_DIR", str(tmp_path))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(generation, "TemporaryDirectory", lambda **kw: TemporaryDirectory(dir=scratch, **kw))

    def audio(source, output):
        output.write_bytes(b"fixture audio")
        return AudioTiming(Decimal("602.125"), Decimal("2.125"))

    monkeypatch.setattr(generation, "extract_audio", audio)
    yield generation.GenerationRequest(uuid4(), video_id, course_id, f"{course_id}/{video_id}.mp4", 1, uuid4())
    assert not list(scratch.iterdir()) and path.read_bytes() == b"original"


def reply(payload, finish="stop"):
    return httpx.Response(200, json={"choices": [
        {"finish_reason": finish, "message": {"content": json.dumps(payload)}},
    ]})


def process(job, platform, check, texts):
    asr = Mock(spec=generation.StreamingRecognizer)
    asr.transcribe_stream.return_value = [
        {"text": text, "start_seconds": i + 0.015, "end_seconds": i + 1}
        for i, text in enumerate(texts)
    ]
    with httpx.Client(transport=httpx.MockTransport(platform), headers={"Authorization": "Bearer synthetic"}) as client:
        return generation.generate_content(job, asr=asr, llm=TongjiServices(client, 180), check_send=check)


def messages(request):
    assert str(request.url) == "https://agi.tongji.edu.cn/v1/chat/completions"
    body = json.loads(request.content)
    assert body["model"] == DEEPSEEK and body["temperature"] == 0 and not body["stream"]
    assert request.extensions["timeout"]["read"] == 180
    system, user = body["messages"]
    assert system["role"] == "system" and user["role"] == "user"
    lines = json.loads(user["content"])
    assert all(set(line) == {"id", "text"} for line in lines)
    return system["content"], lines


@pytest.mark.parametrize("lengths, batch_sizes", [
    ([8, 10], [2]),
    ([8] * 50, [50]),
    ([8] * 51, [50, 1]),
    ([4000, 4000, 1], [2, 1]),
    ([8000] * 15, [1] * 15),
    ([8] * 600, [50] * 12),
])
def test_one_edit_per_batch_then_one_complete_chapter_request(job, lengths, batch_sizes):
    texts = ["测" * n for n in lengths]
    sent = []
    checks = Mock(return_value=None)

    def platform(request):
        prompt, lines = messages(request)
        sent.append(lines)
        if len(sent) <= len(batch_sizes):
            assert "校正" in prompt and "复核" not in prompt and "章节" not in prompt
            return reply({"subtitles": [dict(line, text="校" + line["text"][1:]) for line in lines]})
        assert "章节" in prompt
        return reply({"chapters": [{"title": "主题", "summary": "摘要", "first": 1, "last": len(lines)}]})

    result = process(job, platform, checks, texts)
    assert [len(lines) for lines in sent] == batch_sizes + [len(texts)]
    assert checks.call_args_list == [call(job, "asr", "audio")] + [
        call(job, "llm", "subtitle_text")
    ] * (len(batch_sizes) + 1)
    assert [line for lines in sent[:-1] for line in lines] == [
        {"id": i, "text": text} for i, text in enumerate(texts, 1)
    ]
    assert sent[-1] == [{"id": i, "text": "校" + text[1:]} for i, text in enumerate(texts, 1)]
    for i, segment in enumerate(result.subtitle_segments):
        assert (segment.sequence_no, segment.text) == (i + 1, sent[-1][i]["text"])
        assert (segment.start_seconds, segment.end_seconds) == (Decimal("2.140") + i, Decimal("3.125") + i)
    assert result.chapters[0].end_seconds == Decimal("2.125") + len(texts)


@pytest.mark.parametrize("before", [1, 2, 3])
def test_recheck_before_every_edit_and_before_chapters(job, before):
    sent = []
    checks = Mock(side_effect=[None] * before + [PermissionError()])

    def platform(request):
        _, lines = messages(request)
        sent.append(lines)
        return reply({"subtitles": lines})

    with pytest.raises(generation.GenerationError, match="授权"):
        process(job, platform, checks, ["例句"] * 51)
    assert len(sent) == before - 1


@pytest.mark.parametrize("texts", [
    [], ["有效"] * 50 + ["字" * 8001], ["字" * 8000] * 15 + ["字"], ["\ud800"],
])
def test_invalid_or_oversized_transcript_stops_before_first_edit(job, texts):
    platform = Mock()
    with pytest.raises(generation.GenerationError) as error:
        process(job, platform, Mock(return_value=None), texts)
    assert error.value.kind == "validation"
    platform.assert_not_called()


def test_oversized_corrected_transcript_stops_remaining_requests(job):
    sent = []

    def platform(request):
        _, lines = messages(request)
        sent.append(lines)
        return reply({"subtitles": [dict(line, text="改" * 5000) for line in lines]})

    with pytest.raises(generation.GenerationError, match="校正稿超过"):
        process(job, platform, Mock(return_value=None), ["字" * 4000] * 30)
    assert len(sent) == 13


@pytest.mark.parametrize("step, fault, kind", [
    (1, "timeout", "timeout"), (1, "empty", "validation"), (1, "invalid", "validation"),
    (1, "html", "validation"), (1, "redirect", "llm"), (1, "rate_limit", "rate_limit"),
    (1, "oversize", "validation"), (1, "nul", "validation"), (1, "bad_encoding", "validation"),
    (1, "duplicate", "validation"), (1, "missing", "validation"), (1, "surrogate", "validation"),
    (1, "foreign", "validation"), (1, "swapped", "validation"), (1, "truncated", "validation"),
    (1, "extra", "validation"), (1, "expanded", "validation"), (1, "added", "validation"),
    (2, "missing_summary", "validation"), (2, "incomplete", "validation"), (2, "overlap", "validation"),
    (2, "server", "llm"), (2, "truncated", "validation"), (2, "invalid", "validation"),
    (2, "rate_limit", "rate_limit"), (2, "timeout", "timeout"), (2, "surrogate", "validation"),
])
def test_provider_errors_stop_and_redact(job, step, fault, kind, caplog):
    sent = []
    checks = Mock(return_value=None)

    def platform(request):
        sent.append(request)
        if len(sent) != step:
            return reply({"subtitles": messages(request)[1]})
        if fault == "timeout":
            raise httpx.ReadTimeout("private-data")
        if fault in ("server", "rate_limit", "redirect"):
            status = {"server": 503, "rate_limit": 429, "redirect": 307}[fault]
            return httpx.Response(status, text="private-data", headers={"Location": "https://example.invalid/"})
        if fault == "html":
            return httpx.Response(200, html="<p>private-data</p>")
        if fault == "oversize":
            return httpx.Response(200, text="x" * 1048577)
        if fault == "bad_encoding":
            return httpx.Response(200, content=b"\xff")
        if fault == "truncated":
            return reply({"chapters": []}, finish="length")
        if fault == "invalid":
            return httpx.Response(200, json={"error": "private-data"})
        if step == 1:
            lines = [{"id": 1, "text": "甲。"}, {"id": 2, "text": "乙。"}]
            if fault == "missing":
                lines.pop()
            elif fault == "swapped":
                lines.reverse()
            elif fault == "added":
                lines.append({"id": 3, "text": "丙。"})
            else:
                lines[-1].update({
                    "extra": {"start": 42}, "duplicate": {"id": 1}, "foreign": {"id": 3},
                    "nul": {"text": "a\x00b"}, "empty": {"text": "\n "}, "expanded": {"text": "字" * 200},
                    "surrogate": {"text": "\ud800"},
                }[fault])
            return reply({"subtitles": lines})
        chapters = [{"title": "主题", "summary": "摘要", "first": 1, "last": 1}]
        if fault == "missing_summary":
            chapters[0].pop("summary")
        elif fault == "surrogate":
            chapters[0].update(title="\udfff", last=2)
        elif fault == "overlap":
            chapters.append({**chapters[0], "last": 2})
        return reply({"chapters": chapters})

    with pytest.raises(generation.GenerationError) as err:
        process(job, platform, checks, ["private-data。", "第二句。"])
    assert err.value.kind == kind
    assert len(sent) == step and checks.call_count == step + 1
    for private in ("private-data", "synthetic", job.storage_key):
        assert private not in str(err.value) + caplog.text
