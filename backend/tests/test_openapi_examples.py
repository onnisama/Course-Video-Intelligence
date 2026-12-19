"""在契约副本上验证响应示例，原始 openapi.yaml 由 CI 直接校验。"""

import json
from pathlib import Path
import subprocess
import sys

import pytest
from openapi_spec_validator.readers import read_from_filename

DESIGN = Path(__file__).resolve().parents[2] / "docs" / "design"
VIDEOS = "/api/courses/{course_id}/published-videos"


@pytest.fixture
def spec():
    return read_from_filename(str(DESIGN / "openapi.yaml"))[0]


def write_contract(spec, tmp_path):
    path = tmp_path / "example.json"
    path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def validate(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(DESIGN))
    from check_openapi import validate_contract

    def check(spec):
        validate_contract(write_contract(spec, tmp_path))

    return check


def video_examples(spec):
    media = spec["paths"][VIDEOS]["get"]["responses"]["200"]["content"]["application/json"]
    return media["examples"]


def test_valid_durations_and_empty_list(spec, validate):
    examples = video_examples(spec)
    examples["withVideos"]["value"]["items"][0]["duration_seconds"] = None
    examples["withKnownDuration"]["value"]["items"][0]["duration_seconds"] = 128.5
    examples["empty"]["value"] = {"items": []}
    validate(spec)


def test_cli_rejects_wrong_type_and_locates_field(spec, tmp_path):
    item = video_examples(spec)["withKnownDuration"]["value"]["items"][0]
    item["duration_seconds"] = "128秒"
    contract = write_contract(spec, tmp_path)
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(DESIGN / "check_openapi.py"), str(contract)],
        capture_output=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 1
    for text in (f"GET {VIDEOS}", "200", "withKnownDuration", "$.items[0].duration_seconds"):
        assert text in result.stderr, result.stderr


@pytest.mark.parametrize("change", ["negative", "missing"])
def test_invalid_duration_in_nested_schema(spec, validate, change):
    item = video_examples(spec)["withKnownDuration"]["value"]["items"][0]
    if change == "missing":
        del item["duration_seconds"]
    else:
        item["duration_seconds"] = -1
    with pytest.raises(ValueError, match=r"withKnownDuration.*items\[0\].*duration_seconds"):
        validate(spec)


def test_reused_error_response_checks_single_example(spec, validate):
    response = spec["components"]["responses"]["StudentVideoForbidden"]
    response["content"]["application/json"]["example"]["detail"]["code"] = 403
    with pytest.raises(ValueError) as error:
        validate(spec)
    for text in (f"GET {VIDEOS}", "403", "example", "$.detail.code"):
        assert text in str(error.value)


@pytest.mark.parametrize(("value", "valid"), [(None, True), ("ok", False)])
def test_referenced_example_in_json_subtype(spec, validate, value, valid):
    spec["components"].setdefault("examples", {})["Empty"] = {"value": value}
    spec["paths"]["/api/health"]["get"]["responses"]["200"]["content"] = {
        "application/vendor+json": {
            "schema": {"type": "null"},
            "examples": {"emptyResult": {"$ref": "#/components/examples/Empty"}},
        },
    }
    if valid:
        validate(spec)
    else:
        with pytest.raises(ValueError, match=r"application/vendor\+json.*emptyResult"):
            validate(spec)


def test_explicit_null_is_checked(spec, validate):
    media = spec["paths"]["/api/health"]["get"]["responses"]["200"]["content"]["application/json"]
    media["example"] = None
    with pytest.raises(ValueError, match=r"GET /api/health.*200.*example"):
        validate(spec)


def test_skip_non_json_and_external_values(spec, validate):
    content = spec["paths"]["/api/health"]["get"]["responses"]["200"]["content"]
    content["video/mp4"] = {"schema": {"type": "string"}, "example": None}
    content["application/json"]["examples"] = {"remote": {"externalValue": "https://example.invalid/a"}}
    validate(spec)


def test_invalid_internal_reference_still_fails(spec, validate):
    spec["components"]["schemas"]["Unused"] = {"$ref": "#/components/schemas/Missing"}
    with pytest.raises(ValueError, match="#/components/schemas/Missing"):
        validate(spec)
