"""#33（NFR-SRC-01）压测套件核心逻辑单元测试。

覆盖：
1. M-05 确定性数据生成规格（16 视频 × 625 条 = 10,000 条、95 分钟边界、10 词命中规模与负样本）；
2. 隔离环境安全边界（拦截 18081/28081 与非压测库名）；
3. SRS §5.1 nearest-rank 分位数精确上取整、超时按 3000 ms 计入、失败样本不剔除、仅成功诊断分位；
4. 单请求至多计失败 1 次、结果与隔离校验拦截、单轮失败导致整体验收失败；
5. deploy/perf/perf_app.py 默认生产行为与 Mock 开关 fail-closed 行为。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from app import generation_worker, models
from tests import perf_subtitle_search_runner as runner
from tests import perf_subtitle_search_seed as seeder

_PERF_APP_PATH = Path(__file__).resolve().parents[2] / "deploy" / "perf" / "perf_app.py"


def _load_perf_app_module():
    spec = importlib.util.spec_from_file_location("perf_app_under_test", _PERF_APP_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_m05_generator_matches_srs_scale_and_keyword_counts():
    counts = seeder.verify_generator_invariants()
    assert len(seeder.QUERY_SPECS) == 10
    assert sum(1 for s in seeder.QUERY_SPECS if s.expected_total > 0) == 5
    assert sum(1 for s in seeder.QUERY_SPECS if s.expected_total == 0) == 5
    assert counts["拉格朗日乘数法"] == 8
    assert counts["事务隔离级别"] == 20
    assert counts["边界值等价类"] == 160
    assert counts["时间复杂度"] == 1600
    assert counts["deepseek_100%"] == 48
    assert len(seeder.STUDENT_USERNAMES) == 20
    assert len(set(seeder.STUDENT_USERNAMES)) == 20


def test_isolated_guards_reject_shared_ports_and_databases():
    for bad_port in (18081, 28081):
        with pytest.raises(ValueError):
            seeder.validate_isolated_target(make_url(f"postgresql+psycopg://u:p@127.0.0.1:{bad_port}/course_perf"))
        with pytest.raises(ValueError):
            runner.validate_base_url(f"http://127.0.0.1:{bad_port}")

    for bad_db in ("course_video", "course_video_integration", "course_qq_demo"):
        with pytest.raises(ValueError):
            seeder.validate_isolated_target(make_url(f"postgresql+psycopg://u:p@127.0.0.1:5432/{bad_db}"))

    with pytest.raises(ValueError):
        seeder.validate_isolated_target(make_url("postgresql+psycopg://u:p@db:5432/course_perf"))

    seeder.validate_isolated_target(
        make_url("postgresql+psycopg://u:p@db:5432/course_perf"), allow_non_loopback=True,
    )
    assert runner.validate_base_url("http://127.0.0.1:28083/extra") == "http://127.0.0.1:28083"


def test_nearest_rank_exact_ceiling_without_float_drift():
    assert runner.nearest_rank([], 95) is None
    assert runner.nearest_rank([42.0], 95) == 42.0
    # 1..100 的 14% 精确排名为 14（浮点 0.14 * 100 可能漂移到 14.000000000000002）
    hundred = [float(i) for i in range(1, 101)]
    assert runner.nearest_rank(hundred, 14) == 14.0
    assert runner.nearest_rank(hundred, 50) == 50.0
    assert runner.nearest_rank(hundred, 95) == 95.0
    assert runner.nearest_rank(hundred, 99) == 99.0
    # 1..101 的 95% = ceil(95.95) = 96
    hundred_one = [float(i) for i in range(1, 102)]
    assert runner.nearest_rank(hundred_one, 95) == 96.0


def test_srs_quantile_includes_timeouts_as_3000_and_keeps_failed_samples():
    query = runner.ExpectedQuery(
        index=0, keyword="测试", category="hit", page=1, page_size=20, expected_total=1,
        expected_items=({"video_id": "v1", "video_title": "t1", "segment_id": "s1", "text": "测试", "start_seconds": 9.12},),
    )
    valid_payload = {"page": 1, "page_size": 20, "total": 1, "items": list(query.expected_items)}

    # 18 次成功（10..180 ms）+ 1 次 503（500 ms，非超时失败保留实际耗时）+ 1 次超时（3020 ms -> 按 3000 ms 计入）
    samples = [
        runner.build_request_sample(
            round_index=1, vu_id=i, query=query, started_offset_ms=i * 10.0,
            elapsed_ms=float((i + 1) * 10), timeout_ms=3000.0,
            timed_out=False, network_error=False, http_status=200, json_error=False, payload=valid_payload,
        )
        for i in range(18)
    ]
    samples.append(
        runner.build_request_sample(
            round_index=1, vu_id=18, query=query, started_offset_ms=180.0,
            elapsed_ms=500.0, timeout_ms=3000.0,
            timed_out=False, network_error=False, http_status=503, json_error=False, payload=None,
        )
    )
    samples.append(
        runner.build_request_sample(
            round_index=1, vu_id=19, query=query, started_offset_ms=190.0,
            elapsed_ms=3020.0, timeout_ms=3000.0,
            timed_out=True, network_error=False, http_status=None, json_error=False, payload=None,
        )
    )

    summary = runner.summarize_round(1, samples, wall_seconds=10.0, configured_duration_seconds=10.0)
    assert summary["total_requests"] == 20
    assert summary["success_count"] == 18
    assert summary["failure_count"] == 2
    assert summary["timeout_count"] == 1
    assert summary["http_5xx_count"] == 1
    assert summary["error_rate"] == pytest.approx(0.10)
    # 排序后 20 个分位值：10..180, 500, 3000 -> P95 (rank 19) = 500.0, P99 (rank 20) = 3000.0
    assert summary["all_requests_ms"]["p95"] == 500.0
    assert summary["all_requests_ms"]["p99"] == 3000.0
    assert summary["all_requests_ms"]["max_quantile_capped"] == 3000.0
    assert summary["all_requests_ms"]["max_actual"] == 3020.0
    # 诊断仅成功分位：18 个值 10..180 -> P95 (rank 18) = 180.0
    assert summary["success_only_ms"]["p95"] == 180.0
    assert summary["success_only_ms"]["max"] == 180.0
    # 错误率 10% > 1%，整轮判失败
    assert summary["checks"]["p95_le_500ms"] is True
    assert summary["checks"]["error_rate_le_1pct"] is False
    assert summary["passed"] is False


def test_response_validation_catches_leaks_and_over_3000ms_success():
    query = runner.ExpectedQuery(
        index=5, keyword="未发布草稿专属词", category="miss_draft_only",
        page=1, page_size=20, expected_total=0, expected_items=(),
    )
    leaked = runner.build_request_sample(
        round_index=1, vu_id=0, query=query, started_offset_ms=0.0, elapsed_ms=12.0, timeout_ms=3000.0,
        timed_out=False, network_error=False, http_status=200, json_error=False,
        payload={"page": 1, "page_size": 20, "total": 1, "items": [{"video_id": "x"}]},
    )
    assert leaked.is_failed is True
    assert leaked.is_timeout is False
    assert leaked.failure_kind == "validation_total_mismatch"

    # 即使返回 200 且内容正确，只要总耗时 > 3000 ms 也必须判超时失败并按 3000 ms 计入分位
    slow_200 = runner.build_request_sample(
        round_index=1, vu_id=1, query=query, started_offset_ms=10.0, elapsed_ms=3000.5, timeout_ms=3000.0,
        timed_out=False, network_error=False, http_status=200, json_error=False,
        payload={"page": 1, "page_size": 20, "total": 0, "items": []},
    )
    assert slow_200.is_failed is True
    assert slow_200.is_timeout is True
    assert slow_200.quantile_ms == 3000.0
    assert slow_200.failure_kind == "timeout"


def test_csv_roundtrip_and_offline_analyze(tmp_path: Path):
    query = runner.ExpectedQuery(
        index=0, keyword="拉格朗日乘数法", category="hit_tiny",
        page=1, page_size=20, expected_total=0, expected_items=(),
    )
    samples = [
        runner.build_request_sample(
            round_index=1, vu_id=i % 20, query=query, started_offset_ms=float(i * 5),
            elapsed_ms=25.0 + (i % 10), timeout_ms=3000.0,
            timed_out=False, network_error=False, http_status=200, json_error=False,
            payload={"page": 1, "page_size": 20, "total": 0, "items": []},
        )
        for i in range(100)
    ]
    csv_path = tmp_path / "round_1_samples.csv"
    runner.write_samples_csv(csv_path, samples)
    loaded = runner.load_samples_csv(csv_path)
    assert len(loaded) == 100
    assert runner.analyze_directory(tmp_path) == 0
    assert (tmp_path / "report.recomputed.md").exists()


def test_perf_app_mock_switch_and_fail_closed(monkeypatch):
    perf_app = _load_perf_app_module()

    # 默认 PERF_MOCK_GENERATION=0 -> 正常创建生产应用（无外部处理器）
    app_default = perf_app.create_perf_app({"PERF_MOCK_GENERATION": "0"})
    assert app_default.title == "Course Video Intelligence API"

    # 开启开关但未指定处理器 -> fail-closed
    with pytest.raises(RuntimeError, match="PERF_MOCK_PROCESSOR"):
        perf_app.create_perf_app({"PERF_MOCK_GENERATION": "1"})

    # 非法开关值 -> fail-closed
    with pytest.raises(RuntimeError, match="PERF_MOCK_GENERATION"):
        perf_app.create_perf_app({"PERF_MOCK_GENERATION": "yes"})

    # 正确注入工厂函数 -> 成功构造并传入 create_app
    captured = {}

    def fake_factory(settings):
        captured["delay"] = settings.get("PERF_MOCK_DELAY_SECONDS")

        def processor(request, *, engine, check_send):
            return "ignored"

        return processor

    fake_mod = types.ModuleType("fake_perf_mock_mod")
    fake_mod.build_processor = fake_factory
    monkeypatch.setitem(sys.modules, "fake_perf_mock_mod", fake_mod)

    app_mock = perf_app.create_perf_app({
        "PERF_MOCK_GENERATION": "1",
        "PERF_MOCK_PROCESSOR": "fake_perf_mock_mod:build_processor",
        "PERF_MOCK_DELAY_SECONDS": "45",
    })
    assert app_mock.title == "Course Video Intelligence API"
    assert captured["delay"] == "45"


def test_m05_draft_interference_survives_recovery_scan(engine):
    seeder.seed_m05(engine, password="isolated-test-password")

    assert generation_worker.recover_processing_tasks(engine) == 0

    draft_id = seeder._det_uuid("video:target-draft-01")
    pending_review_id = seeder._det_uuid("video:target-pending-review-01")
    with engine.connect() as connection:
        draft_row = connection.execute(
            sa.select(
                models.videos.c.video_status,
                models.generation_tasks.c.progress,
                models.generation_tasks.c.finished_at,
                models.generation_tasks.c.failure_reason,
            )
            .join(models.generation_tasks, models.generation_tasks.c.video_id == models.videos.c.video_id)
            .where(models.videos.c.video_id == draft_id)
        ).mappings().one()
        pending_review_status = connection.execute(
            sa.select(models.videos.c.video_status).where(models.videos.c.video_id == pending_review_id)
        ).scalar_one()

    assert draft_row["video_status"] == "draft"
    assert draft_row["progress"] == "failed"
    assert draft_row["finished_at"] is not None
    assert draft_row["failure_reason"]
    assert pending_review_status == "pending_review"

    manifest = seeder.export_manifest(engine)
    assert manifest["dataset_spec"]["interference_summary"] == {
        "target_course_draft_videos": 1,
        "target_course_draft_segments": 20,
        "target_course_pending_review_videos": 1,
        "target_course_pending_review_segments": 80,
        "other_course_published_videos": 2,
        "other_course_published_segments": 200,
    }
    by_keyword = {q["keyword"]: q["expected_total"] for q in manifest["queries"]}
    assert len(manifest["queries"]) == len(seeder.QUERY_SPECS)
    for spec in seeder.QUERY_SPECS:
        assert by_keyword[spec.keyword] == spec.expected_total
    assert by_keyword["未发布草稿专属词"] == 0

    # 验证 export_manifest 按数据库实查统计干扰数据，而非返回硬编码常量
    with engine.begin() as connection:
        connection.execute(
            sa.update(models.videos)
            .where(models.videos.c.video_id == draft_id)
            .values(video_status="pending_review")
        )
    drifted_manifest = seeder.export_manifest(engine)
    assert drifted_manifest["dataset_spec"]["interference_summary"] == {
        "target_course_draft_videos": 0,
        "target_course_draft_segments": 0,
        "target_course_pending_review_videos": 2,
        "target_course_pending_review_segments": 100,
        "other_course_published_videos": 2,
        "other_course_published_segments": 200,
    }
