"""#33（NFR-SRC-01）课内字幕搜索 20 并发压测客户端与 SRS §5.1 统计分析工具。

严格实现 SRS §5.1 与测试计划 §6.2 口径：
- 20 个并发虚拟用户，每用户同一时刻最多 1 个在途请求、无思考时间，各持独立学生登录会话；
- 固定 10 个非空关键词（5 命中 + 5 无命中）均匀轮询，请求 page=1&page_size=20；
- 每轮预热 1 分钟（不计入，轮末等在途收口）后计时 5 分钟（到点停止发新请求，等待在途完成或超时）；
- 轮间不清缓存，每轮独立统计；
- 客户端单调时钟 time.perf_counter() 从发送请求到完整接收并解析 JSON；
- 客户端总请求硬期限 3000 ms（使用 asyncio.wait_for 强制总时长上限），禁止自动重试替换样本；
- 每条响应逐项校验状态码、JSON 结构、total、首页顺序与内容（防止泄露受限内容或返回错数仍判成功）；
- 同一请求至多计失败 1 次，另记 timeout 与 5xx；
- nearest-rank 分位数（精确 Decimal 上取整，无浮点漂移）：
  - 主指标覆盖该轮全部请求：非超时请求用实际耗时，超时样本用 3000 ms 计入，不剔除失败样本；
  - 另输出仅成功请求分位数供诊断；
- 单轮达标阈值：P95 ≤ 500 ms、全部成功请求 ≤ 3000 ms、错误率 ≤ 1%；三轮全部达标才算通过。

安全边界：
- 无条件拒绝连接共享联调端口（18081 / 28081）。
- 测试密码仅通过环境变量读取，不写入日志、CSV、JSON 或 Markdown 报告。
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from collections.abc import Sequence
import csv
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal, ROUND_CEILING
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import time
from typing import Any
from urllib.parse import urlparse

import httpx

DEFAULT_VUS = 20
DEFAULT_ROUNDS = 3
DEFAULT_WARMUP_SECONDS = 60.0
DEFAULT_DURATION_SECONDS = 300.0
DEFAULT_TIMEOUT_MS = 3000.0
DEFAULT_RTT_PROBES = 30
P95_THRESHOLD_MS = 500.0
MAX_SUCCESS_THRESHOLD_MS = 3000.0
ERROR_RATE_THRESHOLD = 0.01

PASSWORD_ENV_PRIMARY = "PERF_TEST_PASSWORD"
PASSWORD_ENV_FALLBACK = "SEED_TEST_PASSWORD"
_BLOCKED_PORTS = frozenset({18081, 28081})

SAMPLE_CSV_FIELDS = (
    "round_index",
    "vu_id",
    "keyword_index",
    "keyword",
    "started_offset_ms",
    "elapsed_ms",
    "quantile_ms",
    "http_status",
    "is_failed",
    "is_timeout",
    "is_5xx",
    "failure_kind",
    "returned_total",
    "returned_items",
)


@dataclass(frozen=True)
class ExpectedQuery:
    index: int
    keyword: str
    category: str
    page: int
    page_size: int
    expected_total: int
    expected_items: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class RequestSample:
    round_index: int
    vu_id: int
    keyword_index: int
    keyword: str
    started_offset_ms: float
    elapsed_ms: float
    quantile_ms: float
    http_status: int | None
    is_failed: bool
    is_timeout: bool
    is_5xx: bool
    failure_kind: str
    returned_total: int | None
    returned_items: int | None


def validate_base_url(base_url: str) -> str:
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"无效的 --base-url：{base_url!r}")
    if parsed.port in _BLOCKED_PORTS:
        raise ValueError(f"拒绝向共享联调端口 {parsed.port} 发起压测。")
    return f"{parsed.scheme}://{parsed.netloc}"


def nearest_rank(values: Sequence[float], percentile: float) -> float | None:
    """按精确 nearest-rank 定义计算百分位数（使用 Decimal 避免浮点上取整偏移）。"""
    if not values:
        return None
    if not 0 < percentile <= 100:
        raise ValueError(f"百分位必须在 (0, 100] 范围内：{percentile}")
    ordered = sorted(values)
    raw = (Decimal(str(percentile)) * Decimal(len(ordered))) / Decimal(100)
    rank = int(raw.to_integral_value(rounding=ROUND_CEILING))
    rank = max(1, min(len(ordered), rank))
    return float(ordered[rank - 1])


def validate_search_payload(payload: Any, expected: ExpectedQuery) -> tuple[bool, str, int | None, int | None]:
    """核对响应结构、total、首页顺序及每条命中字段，防止受限泄露或错数计为成功。"""
    if not isinstance(payload, dict):
        return False, "validation_not_object", None, None

    page = payload.get("page")
    page_size = payload.get("page_size")
    total = payload.get("total")
    items = payload.get("items")

    if not isinstance(total, int) or isinstance(total, bool):
        return False, "validation_invalid_total", None, None
    if not isinstance(items, list):
        return False, "validation_invalid_items", total, None

    if page != expected.page or page_size != expected.page_size:
        return False, "validation_pagination_mismatch", total, len(items)
    if total != expected.expected_total:
        return False, "validation_total_mismatch", total, len(items)
    if len(items) != len(expected.expected_items):
        return False, "validation_item_count_mismatch", total, len(items)

    for actual, exp in zip(items, expected.expected_items, strict=True):
        if not isinstance(actual, dict):
            return False, "validation_item_not_object", total, len(items)
        if (
            actual.get("video_id") != exp["video_id"]
            or actual.get("video_title") != exp["video_title"]
            or actual.get("segment_id") != exp["segment_id"]
            or actual.get("text") != exp["text"]
        ):
            return False, "validation_item_mismatch", total, len(items)
        actual_start = actual.get("start_seconds")
        if not isinstance(actual_start, (int, float)) or isinstance(actual_start, bool):
            return False, "validation_start_seconds_invalid", total, len(items)
        if abs(float(actual_start) - float(exp["start_seconds"])) > 1e-6:
            return False, "validation_start_seconds_mismatch", total, len(items)

    return True, "", total, len(items)


def build_request_sample(
    *,
    round_index: int,
    vu_id: int,
    query: ExpectedQuery,
    started_offset_ms: float,
    elapsed_ms: float,
    timeout_ms: float,
    timed_out: bool,
    network_error: bool,
    http_status: int | None,
    json_error: bool,
    payload: Any,
) -> RequestSample:
    """将单次请求结果归一化为 SRS §5.1 样本，保证同一请求至多计失败 1 次。"""
    is_timeout = timed_out or elapsed_ms > timeout_ms
    is_5xx = (http_status is not None) and (500 <= http_status <= 599)

    if is_timeout:
        return RequestSample(
            round_index=round_index,
            vu_id=vu_id,
            keyword_index=query.index,
            keyword=query.keyword,
            started_offset_ms=started_offset_ms,
            elapsed_ms=elapsed_ms,
            quantile_ms=timeout_ms,
            http_status=http_status,
            is_failed=True,
            is_timeout=True,
            is_5xx=is_5xx,
            failure_kind="timeout",
            returned_total=None,
            returned_items=None,
        )

    if network_error:
        return RequestSample(
            round_index=round_index,
            vu_id=vu_id,
            keyword_index=query.index,
            keyword=query.keyword,
            started_offset_ms=started_offset_ms,
            elapsed_ms=elapsed_ms,
            quantile_ms=elapsed_ms,
            http_status=None,
            is_failed=True,
            is_timeout=False,
            is_5xx=False,
            failure_kind="network_error",
            returned_total=None,
            returned_items=None,
        )

    if http_status != 200:
        return RequestSample(
            round_index=round_index,
            vu_id=vu_id,
            keyword_index=query.index,
            keyword=query.keyword,
            started_offset_ms=started_offset_ms,
            elapsed_ms=elapsed_ms,
            quantile_ms=elapsed_ms,
            http_status=http_status,
            is_failed=True,
            is_timeout=False,
            is_5xx=is_5xx,
            failure_kind="http_5xx" if is_5xx else f"http_{http_status}",
            returned_total=None,
            returned_items=None,
        )

    if json_error:
        return RequestSample(
            round_index=round_index,
            vu_id=vu_id,
            keyword_index=query.index,
            keyword=query.keyword,
            started_offset_ms=started_offset_ms,
            elapsed_ms=elapsed_ms,
            quantile_ms=elapsed_ms,
            http_status=http_status,
            is_failed=True,
            is_timeout=False,
            is_5xx=False,
            failure_kind="json_parse_error",
            returned_total=None,
            returned_items=None,
        )

    valid, reason, returned_total, returned_items = validate_search_payload(payload, query)
    return RequestSample(
        round_index=round_index,
        vu_id=vu_id,
        keyword_index=query.index,
        keyword=query.keyword,
        started_offset_ms=started_offset_ms,
        elapsed_ms=elapsed_ms,
        quantile_ms=elapsed_ms,
        http_status=http_status,
        is_failed=not valid,
        is_timeout=False,
        is_5xx=False,
        failure_kind="" if valid else reason,
        returned_total=returned_total,
        returned_items=returned_items,
    )


def summarize_round(
    round_index: int,
    samples: Sequence[RequestSample],
    *,
    wall_seconds: float,
    configured_duration_seconds: float,
    warmup_requests: int = 0,
    warmup_failures: int = 0,
    p95_threshold_ms: float = P95_THRESHOLD_MS,
    max_success_threshold_ms: float = MAX_SUCCESS_THRESHOLD_MS,
    error_rate_threshold: float = ERROR_RATE_THRESHOLD,
) -> dict[str, Any]:
    """按 SRS §5.1 口径汇总单轮全部指标与达标判定。"""
    total = len(samples)
    failed = sum(1 for s in samples if s.is_failed)
    succeeded = total - failed
    timeouts = sum(1 for s in samples if s.is_timeout)
    count_5xx = sum(1 for s in samples if s.is_5xx)
    error_rate = (failed / total) if total > 0 else 1.0

    all_quantile_values = [s.quantile_ms for s in samples]
    all_actual_values = [s.elapsed_ms for s in samples]
    success_values = [s.elapsed_ms for s in samples if not s.is_failed]

    all_p50 = nearest_rank(all_quantile_values, 50)
    all_p95 = nearest_rank(all_quantile_values, 95)
    all_p99 = nearest_rank(all_quantile_values, 99)
    all_max_quantile = max(all_quantile_values) if all_quantile_values else None
    all_max_actual = max(all_actual_values) if all_actual_values else None

    success_p50 = nearest_rank(success_values, 50)
    success_p95 = nearest_rank(success_values, 95)
    success_p99 = nearest_rank(success_values, 99)
    success_max = max(success_values) if success_values else None

    failure_breakdown = dict(Counter(s.failure_kind for s in samples if s.is_failed))

    by_keyword: list[dict[str, Any]] = []
    keyword_indices = sorted({s.keyword_index for s in samples})
    for kw_idx in keyword_indices:
        kw_samples = [s for s in samples if s.keyword_index == kw_idx]
        kw_q = [s.quantile_ms for s in kw_samples]
        by_keyword.append({
            "keyword_index": kw_idx,
            "keyword": kw_samples[0].keyword,
            "requests": len(kw_samples),
            "failures": sum(1 for s in kw_samples if s.is_failed),
            "timeouts": sum(1 for s in kw_samples if s.is_timeout),
            "p50_ms": nearest_rank(kw_q, 50),
            "p95_ms": nearest_rank(kw_q, 95),
            "p99_ms": nearest_rank(kw_q, 99),
            "max_ms": max(kw_q) if kw_q else None,
        })

    p95_pass = (all_p95 is not None) and (all_p95 <= p95_threshold_ms)
    success_max_pass = (success_max is None) or (success_max <= max_success_threshold_ms)
    error_rate_pass = (total > 0) and (error_rate <= error_rate_threshold)
    passed = bool(total > 0 and p95_pass and success_max_pass and error_rate_pass)

    rps_total = (total / wall_seconds) if wall_seconds > 0 else 0.0
    rps_success = (succeeded / wall_seconds) if wall_seconds > 0 else 0.0

    return {
        "round_index": round_index,
        "configured_duration_seconds": configured_duration_seconds,
        "wall_seconds": round(wall_seconds, 4),
        "warmup_requests": warmup_requests,
        "warmup_failures": warmup_failures,
        "total_requests": total,
        "success_count": succeeded,
        "failure_count": failed,
        "timeout_count": timeouts,
        "http_5xx_count": count_5xx,
        "error_rate": error_rate,
        "throughput_rps": rps_total,
        "success_throughput_rps": rps_success,
        "all_requests_ms": {
            "p50": all_p50,
            "p95": all_p95,
            "p99": all_p99,
            "max_quantile_capped": all_max_quantile,
            "max_actual": all_max_actual,
        },
        "success_only_ms": {
            "p50": success_p50,
            "p95": success_p95,
            "p99": success_p99,
            "max": success_max,
        },
        "failure_breakdown": failure_breakdown,
        "by_keyword": by_keyword,
        "checks": {
            "p95_le_500ms": p95_pass,
            "all_success_le_3000ms": success_max_pass,
            "error_rate_le_1pct": error_rate_pass,
        },
        "passed": passed,
    }


def write_samples_csv(path: Path, samples: Sequence[RequestSample]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=SAMPLE_CSV_FIELDS)
        writer.writeheader()
        for sample in samples:
            row = asdict(sample)
            row["started_offset_ms"] = f"{sample.started_offset_ms:.3f}"
            row["elapsed_ms"] = f"{sample.elapsed_ms:.3f}"
            row["quantile_ms"] = f"{sample.quantile_ms:.3f}"
            row["is_failed"] = "1" if sample.is_failed else "0"
            row["is_timeout"] = "1" if sample.is_timeout else "0"
            row["is_5xx"] = "1" if sample.is_5xx else "0"
            writer.writerow(row)


def load_samples_csv(path: Path) -> list[RequestSample]:
    samples: list[RequestSample] = []
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            samples.append(
                RequestSample(
                    round_index=int(row["round_index"]),
                    vu_id=int(row["vu_id"]),
                    keyword_index=int(row["keyword_index"]),
                    keyword=row["keyword"],
                    started_offset_ms=float(row["started_offset_ms"]),
                    elapsed_ms=float(row["elapsed_ms"]),
                    quantile_ms=float(row["quantile_ms"]),
                    http_status=int(row["http_status"]) if row["http_status"] else None,
                    is_failed=row["is_failed"] == "1",
                    is_timeout=row["is_timeout"] == "1",
                    is_5xx=row["is_5xx"] == "1",
                    failure_kind=row["failure_kind"],
                    returned_total=int(row["returned_total"]) if row["returned_total"] else None,
                    returned_items=int(row["returned_items"]) if row["returned_items"] else None,
                )
            )
    return samples


def _fmt_ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def render_markdown_report(summary: dict[str, Any]) -> str:
    meta = summary["meta"]
    rtt = summary.get("baseline_rtt_ms") or {}
    rounds: list[dict[str, Any]] = summary["rounds"]
    verdict = "PASS（全部轮次达标）" if summary["overall_passed"] else "FAIL（存在未达标轮次）"

    lines = [
        "# `#33` 课内字幕搜索性能压测统计摘要",
        "",
        f"- **总体判定**：`{verdict}`",
        f"- **运行时间（UTC）**：`{meta.get('started_at_utc', '-')}` ~ `{meta.get('finished_at_utc', '-')}`",
        f"- **数据集**：`{meta.get('dataset_id', 'M-05')}`（目标课程 `{meta.get('course_id', '-')}`）",
        f"- **并发与轮次**：`{meta.get('vus')}` VU（无思考时间）× `{meta.get('rounds')}` 轮（每轮预热 `{meta.get('warmup_seconds')}s` + 正式 `{meta.get('duration_seconds')}s`，硬超时 `{meta.get('timeout_ms')} ms`，禁重试）",
        f"- **链路拓扑**：`{meta.get('topology', '-')}`",
        f"- **客户端环境**：`{meta.get('client_os', '-')}` · Python `{meta.get('client_python', '-')}` · httpx `{meta.get('client_httpx', '-')}`",
    ]
    if rtt:
        lines.append(
            f"- **基线 RTT（`/api/health`，{rtt.get('probes', 0)} 次）**："
            f"min `{_fmt_ms(rtt.get('min'))} ms` / P50 `{_fmt_ms(rtt.get('p50'))} ms` / "
            f"P95 `{_fmt_ms(rtt.get('p95'))} ms` / max `{_fmt_ms(rtt.get('max'))} ms`"
        )

    lines.extend([
        "",
        "## 逐轮汇总（主指标：全部请求 nearest-rank，超时按 3000 ms 计入）",
        "",
        "| 轮次 | 总请求 | 成功 | 失败 | 超时 | 5xx | 错误率 | 吞吐 (RPS) | P50 (ms) | P95 (ms) | P99 (ms) | Max 实测 (ms) | 仅成功 P95 (ms) | 仅成功 Max (ms) | 判定 |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ])
    for item in rounds:
        all_m = item["all_requests_ms"]
        ok_m = item["success_only_ms"]
        lines.append(
            f"| R{item['round_index']} "
            f"| {item['total_requests']} "
            f"| {item['success_count']} "
            f"| {item['failure_count']} "
            f"| {item['timeout_count']} "
            f"| {item['http_5xx_count']} "
            f"| {item['error_rate'] * 100:.3f}% "
            f"| {item['throughput_rps']:.2f} "
            f"| {_fmt_ms(all_m['p50'])} "
            f"| {_fmt_ms(all_m['p95'])} "
            f"| {_fmt_ms(all_m['p99'])} "
            f"| {_fmt_ms(all_m['max_actual'])} "
            f"| {_fmt_ms(ok_m['p95'])} "
            f"| {_fmt_ms(ok_m['max'])} "
            f"| {'PASS' if item['passed'] else 'FAIL'} |"
        )

    lines.extend(["", "## 关键词分布与时延明细（按轮次）", ""])
    for item in rounds:
        lines.append(f"### 第 {item['round_index']} 轮")
        if item["failure_breakdown"]:
            lines.append(f"- 失败分类：`{json.dumps(item['failure_breakdown'], ensure_ascii=False)}`")
        lines.extend([
            "",
            "| # | 关键词 | 请求数 | 失败 | 超时 | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) |",
            "|---:|---|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for kw in item["by_keyword"]:
            escaped_kw = kw["keyword"].replace("|", "\\|")
            lines.append(
                f"| {kw['keyword_index']} | `{escaped_kw}` | {kw['requests']} | {kw['failures']} | {kw['timeouts']} "
                f"| {_fmt_ms(kw['p50_ms'])} | {_fmt_ms(kw['p95_ms'])} | {_fmt_ms(kw['p99_ms'])} | {_fmt_ms(kw['max_ms'])} |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _load_manifest(path: Path) -> tuple[str, list[str], tuple[ExpectedQuery, ...], dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    course_id = raw["target_course"]["course_id"]
    students = list(raw["students"])
    queries = tuple(
        ExpectedQuery(
            index=int(q["index"]),
            keyword=q["keyword"],
            category=q["category"],
            page=int(q["page"]),
            page_size=int(q["page_size"]),
            expected_total=int(q["expected_total"]),
            expected_items=tuple(q["expected_items"]),
        )
        for q in raw["queries"]
    )
    if len(queries) != 10:
        raise ValueError(f"manifest 关键词数量须为 10，实际 {len(queries)}。")
    return course_id, students, queries, raw


def _resolve_password() -> str:
    password = os.environ.get(PASSWORD_ENV_PRIMARY) or os.environ.get(PASSWORD_ENV_FALLBACK)
    if not password:
        raise SystemExit(f"请通过环境变量 {PASSWORD_ENV_PRIMARY}（或 {PASSWORD_ENV_FALLBACK}）提供压测账号密码。")
    return password


async def _measure_baseline_rtt(origin: str, probes: int) -> dict[str, Any]:
    samples_ms: list[float] = []
    async with httpx.AsyncClient(
        base_url=origin,
        timeout=httpx.Timeout(5.0),
        transport=httpx.AsyncHTTPTransport(retries=0),
        trust_env=False,
    ) as client:
        # 丢弃首次建连预热
        warmup = await client.get("/api/health")
        if warmup.status_code != 200:
            raise RuntimeError(f"健康检查失败：HTTP {warmup.status_code}")
        for _ in range(probes):
            t0 = time.perf_counter()
            resp = await client.get("/api/health")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if resp.status_code != 200:
                raise RuntimeError(f"RTT 探测期间健康检查异常：HTTP {resp.status_code}")
            samples_ms.append(elapsed_ms)

    return {
        "probes": len(samples_ms),
        "min": min(samples_ms),
        "mean": statistics.fmean(samples_ms),
        "p50": nearest_rank(samples_ms, 50),
        "p95": nearest_rank(samples_ms, 95),
        "max": max(samples_ms),
    }


async def _login_virtual_users(
    origin: str,
    usernames: Sequence[str],
    password: str,
    timeout_seconds: float,
) -> list[httpx.AsyncClient]:
    clients: list[httpx.AsyncClient] = []
    try:
        for username in usernames:
            client = httpx.AsyncClient(
                base_url=origin,
                headers={"Origin": origin},
                timeout=httpx.Timeout(timeout_seconds),
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
                transport=httpx.AsyncHTTPTransport(retries=0),
                trust_env=False,
            )
            clients.append(client)
            login_resp = await client.post("/api/auth/login", json={"username": username, "password": password})
            if login_resp.status_code != 200:
                raise RuntimeError(f"压测账号 {username} 登录失败：HTTP {login_resp.status_code}")
            me_resp = await client.get("/api/auth/me")
            if me_resp.status_code != 200:
                raise RuntimeError(f"压测账号 {username} 会话复核失败：HTTP {me_resp.status_code}")
    except Exception:
        for client in clients:
            await client.aclose()
        raise
    return clients


async def _execute_one_search(
    client: httpx.AsyncClient,
    search_path: str,
    query: ExpectedQuery,
    *,
    round_index: int,
    vu_id: int,
    round_origin_perf: float,
    timeout_ms: float,
) -> RequestSample:
    timeout_seconds = timeout_ms / 1000.0
    params = {"keyword": query.keyword, "page": query.page, "page_size": query.page_size}
    t0 = time.perf_counter()
    started_offset_ms = (t0 - round_origin_perf) * 1000.0

    async def _do_request() -> tuple[int, bool, Any]:
        response = await client.get(search_path, params=params)
        status = response.status_code
        if status != 200:
            await response.aread()
            return status, False, None
        try:
            data = response.json()
            return status, False, data
        except ValueError:
            return status, True, None

    try:
        http_status, json_error, payload = await asyncio.wait_for(_do_request(), timeout=timeout_seconds)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return build_request_sample(
            round_index=round_index,
            vu_id=vu_id,
            query=query,
            started_offset_ms=started_offset_ms,
            elapsed_ms=elapsed_ms,
            timeout_ms=timeout_ms,
            timed_out=False,
            network_error=False,
            http_status=http_status,
            json_error=json_error,
            payload=payload,
        )
    except (TimeoutError, httpx.TimeoutException):
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return build_request_sample(
            round_index=round_index,
            vu_id=vu_id,
            query=query,
            started_offset_ms=started_offset_ms,
            elapsed_ms=elapsed_ms,
            timeout_ms=timeout_ms,
            timed_out=True,
            network_error=False,
            http_status=None,
            json_error=False,
            payload=None,
        )
    except httpx.HTTPError:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return build_request_sample(
            round_index=round_index,
            vu_id=vu_id,
            query=query,
            started_offset_ms=started_offset_ms,
            elapsed_ms=elapsed_ms,
            timeout_ms=timeout_ms,
            timed_out=False,
            network_error=True,
            http_status=None,
            json_error=False,
            payload=None,
        )


async def _run_window(
    clients: Sequence[httpx.AsyncClient],
    search_path: str,
    queries: Sequence[ExpectedQuery],
    *,
    round_index: int,
    duration_seconds: float,
    timeout_ms: float,
    collect_samples: bool,
) -> tuple[list[RequestSample], int, int, float]:
    """以指定并发在窗口内循环发压，无思考时间，到点停止发新请求并等待全部在途请求收口。"""
    num_queries = len(queries)
    window_start = time.perf_counter()
    deadline = window_start + duration_seconds

    async def _worker(vu_id: int, client: httpx.AsyncClient) -> tuple[list[RequestSample], int, int]:
        local_samples: list[RequestSample] = []
        count = 0
        failures = 0
        cursor = vu_id % num_queries
        while time.perf_counter() < deadline:
            sample = await _execute_one_search(
                client,
                search_path,
                queries[cursor],
                round_index=round_index,
                vu_id=vu_id,
                round_origin_perf=window_start,
                timeout_ms=timeout_ms,
            )
            count += 1
            if sample.is_failed:
                failures += 1
            if collect_samples:
                local_samples.append(sample)
            cursor = (cursor + 1) % num_queries
        return local_samples, count, failures

    results = await asyncio.gather(*(_worker(idx, client) for idx, client in enumerate(clients)))
    wall_seconds = time.perf_counter() - window_start

    all_samples: list[RequestSample] = []
    total_count = 0
    total_failures = 0
    for local_samples, count, failures in results:
        total_count += count
        total_failures += failures
        if collect_samples:
            all_samples.extend(local_samples)
    if collect_samples:
        all_samples.sort(key=lambda s: (s.started_offset_ms, s.vu_id))
    return all_samples, total_count, total_failures, wall_seconds


async def _preflight_verify(
    client: httpx.AsyncClient,
    search_path: str,
    queries: Sequence[ExpectedQuery],
    timeout_ms: float,
) -> None:
    """正式压测前逐词自检一次，尽早暴露清单失配或隔离错误。"""
    now = time.perf_counter()
    for query in queries:
        sample = await _execute_one_search(
            client, search_path, query, round_index=0, vu_id=0, round_origin_perf=now, timeout_ms=timeout_ms,
        )
        if sample.is_failed:
            raise RuntimeError(
                f"启动前逐词校验失败：keyword={query.keyword!r}, status={sample.http_status}, "
                f"kind={sample.failure_kind}, returned_total={sample.returned_total}, "
                f"expected_total={query.expected_total}"
            )


async def run_load_test(args: argparse.Namespace) -> int:
    origin = validate_base_url(args.base_url)
    course_id, students, queries, manifest = _load_manifest(args.manifest)
    if len(students) < args.vus:
        raise ValueError(f"manifest 学生账号仅 {len(students)} 个，少于并发数 {args.vus}。")
    password = _resolve_password()

    output_dir: Path = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    search_path = f"/api/courses/{course_id}/subtitle-search"

    started_at_utc = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    print(f"[preflight] 测量基线 RTT ({args.rtt_probes} 次 /api/health)...", flush=True)
    baseline_rtt = await _measure_baseline_rtt(origin, args.rtt_probes)
    print(
        f"[preflight] RTT: min={baseline_rtt['min']:.2f}ms p50={baseline_rtt['p50']:.2f}ms "
        f"p95={baseline_rtt['p95']:.2f}ms max={baseline_rtt['max']:.2f}ms",
        flush=True,
    )

    print(f"[preflight] 登录 {args.vus} 个独立学生虚拟用户...", flush=True)
    clients = await _login_virtual_users(origin, students[: args.vus], password, args.timeout_ms / 1000.0)
    try:
        print("[preflight] 逐词核验 10 个固定关键词与预期真值...", flush=True)
        await _preflight_verify(clients[0], search_path, queries, args.timeout_ms)
        print("[preflight] 10 个关键词预检全部通过。", flush=True)

        round_summaries: list[dict[str, Any]] = []
        for round_idx in range(1, args.rounds + 1):
            warmup_count = 0
            warmup_failures = 0
            if args.warmup_seconds > 0:
                print(
                    f"[round {round_idx}/{args.rounds}] 预热 {args.warmup_seconds:.0f}s ({args.vus} VU)...",
                    flush=True,
                )
                _, warmup_count, warmup_failures, _ = await _run_window(
                    clients,
                    search_path,
                    queries,
                    round_index=round_idx,
                    duration_seconds=args.warmup_seconds,
                    timeout_ms=args.timeout_ms,
                    collect_samples=False,
                )
                print(
                    f"[round {round_idx}/{args.rounds}] 预热完成：请求={warmup_count}，失败={warmup_failures}（已排除）",
                    flush=True,
                )

            print(
                f"[round {round_idx}/{args.rounds}] 开始正式计时 {args.duration_seconds:.0f}s ({args.vus} VU)...",
                flush=True,
            )
            samples, _, _, wall_seconds = await _run_window(
                clients,
                search_path,
                queries,
                round_index=round_idx,
                duration_seconds=args.duration_seconds,
                timeout_ms=args.timeout_ms,
                collect_samples=True,
            )
            csv_path = output_dir / f"round_{round_idx}_samples.csv"
            write_samples_csv(csv_path, samples)

            round_summary = summarize_round(
                round_idx,
                samples,
                wall_seconds=wall_seconds,
                configured_duration_seconds=args.duration_seconds,
                warmup_requests=warmup_count,
                warmup_failures=warmup_failures,
            )
            round_summaries.append(round_summary)
            all_m = round_summary["all_requests_ms"]
            ok_m = round_summary["success_only_ms"]
            print(
                f"[round {round_idx}/{args.rounds}] 完成({'PASS' if round_summary['passed'] else 'FAIL'}): "
                f"total={round_summary['total_requests']} ok={round_summary['success_count']} "
                f"fail={round_summary['failure_count']} timeout={round_summary['timeout_count']} "
                f"5xx={round_summary['http_5xx_count']} err={round_summary['error_rate']*100:.3f}% "
                f"rps={round_summary['throughput_rps']:.2f} "
                f"p50={_fmt_ms(all_m['p50'])}ms p95={_fmt_ms(all_m['p95'])}ms "
                f"p99={_fmt_ms(all_m['p99'])}ms max={_fmt_ms(all_m['max_actual'])}ms "
                f"ok_max={_fmt_ms(ok_m['max'])}ms",
                flush=True,
            )
    finally:
        for client in clients:
            await client.aclose()

    finished_at_utc = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    overall_passed = bool(round_summaries) and all(item["passed"] for item in round_summaries)
    summary = {
        "meta": {
            "dataset_id": manifest.get("dataset_id", "M-05"),
            "course_id": course_id,
            "vus": args.vus,
            "rounds": args.rounds,
            "warmup_seconds": args.warmup_seconds,
            "duration_seconds": args.duration_seconds,
            "timeout_ms": args.timeout_ms,
            "topology": args.topology,
            "started_at_utc": started_at_utc,
            "finished_at_utc": finished_at_utc,
            "client_os": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "client_python": platform.python_version(),
            "client_httpx": httpx.__version__,
        },
        "baseline_rtt_ms": baseline_rtt,
        "thresholds": {
            "p95_ms_lte": P95_THRESHOLD_MS,
            "success_max_ms_lte": MAX_SUCCESS_THRESHOLD_MS,
            "error_rate_lte": ERROR_RATE_THRESHOLD,
        },
        "rounds": round_summaries,
        "overall_passed": overall_passed,
    }

    summary_path = output_dir / "summary.json"
    report_path = output_dir / "report.md"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report_path.write_text(render_markdown_report(summary), encoding="utf-8")
    print(f"[done] 汇总已写入：{summary_path} 与 {report_path}", flush=True)
    return 0 if overall_passed else 1


def analyze_directory(input_dir: Path) -> int:
    """从已落盘的 round_*_samples.csv 离线复算 SRS §5.1 指标并重新生成 report.md。"""
    csv_files = sorted(input_dir.glob("round_*_samples.csv"))
    if not csv_files:
        raise SystemExit(f"目录 {input_dir} 下未找到 round_*_samples.csv。")

    existing_summary_path = input_dir / "summary.json"
    existing = json.loads(existing_summary_path.read_text(encoding="utf-8")) if existing_summary_path.exists() else {}
    existing_rounds = {item["round_index"]: item for item in existing.get("rounds", [])}

    recomputed: list[dict[str, Any]] = []
    for csv_path in csv_files:
        samples = load_samples_csv(csv_path)
        if not samples:
            raise SystemExit(f"样本文件为空：{csv_path}")
        round_idx = samples[0].round_index
        prev = existing_rounds.get(round_idx, {})
        inferred_wall = max((s.started_offset_ms + s.elapsed_ms) for s in samples) / 1000.0
        wall_seconds = float(prev.get("wall_seconds", inferred_wall))
        configured_duration = float(prev.get("configured_duration_seconds", existing.get("meta", {}).get("duration_seconds", wall_seconds)))
        recomputed.append(
            summarize_round(
                round_idx,
                samples,
                wall_seconds=wall_seconds,
                configured_duration_seconds=configured_duration,
                warmup_requests=int(prev.get("warmup_requests", 0)),
                warmup_failures=int(prev.get("warmup_failures", 0)),
            )
        )

    recomputed.sort(key=lambda item: item["round_index"])
    overall_passed = bool(recomputed) and all(item["passed"] for item in recomputed)
    summary = {
        "meta": existing.get("meta", {"rounds": len(recomputed)}),
        "baseline_rtt_ms": existing.get("baseline_rtt_ms", {}),
        "thresholds": {
            "p95_ms_lte": P95_THRESHOLD_MS,
            "success_max_ms_lte": MAX_SUCCESS_THRESHOLD_MS,
            "error_rate_lte": ERROR_RATE_THRESHOLD,
        },
        "rounds": recomputed,
        "overall_passed": overall_passed,
    }
    report = render_markdown_report(summary)
    (input_dir / "summary.recomputed.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    (input_dir / "report.recomputed.md").write_text(report, encoding="utf-8")
    print(report)
    return 0 if overall_passed else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="#33（NFR-SRC-01）课内字幕搜索压测与统计工具")
    sub = parser.add_subparsers(dest="command", required=True)

    run_cmd = sub.add_parser("run", help="执行 RTT 探测、预热、多轮 20 并发压测并输出报告")
    run_cmd.add_argument("--base-url", required=True, help="隔离压测站入口（如 http://127.0.0.1:28083）")
    run_cmd.add_argument("--manifest", type=Path, required=True, help="M-05 预期真值 manifest.json 路径")
    run_cmd.add_argument("--output-dir", type=Path, required=True, help="原始样本与汇总输出目录")
    run_cmd.add_argument("--vus", type=int, default=DEFAULT_VUS, help="并发虚拟用户数（默认 20）")
    run_cmd.add_argument("--rounds", type=int, default=DEFAULT_ROUNDS, help="独立测试轮次（默认 3）")
    run_cmd.add_argument("--warmup-seconds", type=float, default=DEFAULT_WARMUP_SECONDS, help="每轮预热秒数（默认 60）")
    run_cmd.add_argument("--duration-seconds", type=float, default=DEFAULT_DURATION_SECONDS, help="每轮正式计时秒数（默认 300）")
    run_cmd.add_argument("--timeout-ms", type=float, default=DEFAULT_TIMEOUT_MS, help="客户端总请求硬超时毫秒数（默认 3000）")
    run_cmd.add_argument("--rtt-probes", type=int, default=DEFAULT_RTT_PROBES, help="基线 RTT 探测次数（默认 30）")
    run_cmd.add_argument("--topology", default="local-client -> nginx -> backend -> pg17", help="记录在报告中的压测拓扑说明")

    analyze_cmd = sub.add_parser("analyze", help="从已保存的原始样本 CSV 离线复算 SRS §5.1 指标")
    analyze_cmd.add_argument("--input-dir", type=Path, required=True, help="包含 round_*_samples.csv 的目录")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "run":
        if args.vus < 1 or args.rounds < 1 or args.duration_seconds <= 0 or args.warmup_seconds < 0 or args.timeout_ms <= 0:
            raise SystemExit("并发数、轮次、时长与超时参数必须合法。")
        code = asyncio.run(run_load_test(args))
        raise SystemExit(code)
    if args.command == "analyze":
        raise SystemExit(analyze_directory(args.input_dir))


if __name__ == "__main__":
    main()
