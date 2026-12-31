"""离线核对处理器执行区间与同一轮检索时间窗。只读测试产物，不连数据库。"""

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
from uuid import UUID

_SLOT = re.compile(r"perf33 task=(\S+) start=(\S+) end=(\S+) elapsed_s=")


def _timestamp(value: str) -> datetime:
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("时间戳须包含时区，请使用 Z 或明确的 UTC 偏移。")
    return instant


def check_window(generation: dict, summary: dict, log: str) -> dict:
    """以实际持有执行槽的时间为准，排队时间和无关任务均不算作覆盖。"""
    meta = summary["meta"]
    start, end = (_timestamp(meta[key]) for key in ("started_at_utc", "finished_at_utc"))
    if end <= start:
        raise ValueError("检索窗口的结束时间须晚于开始时间。")
    rows = generation["tasks"]
    count = generation["count"]
    tasks = {UUID(task["task_id"]) for task in rows}
    if not rows or len(rows) != count or len(tasks) != count:
        raise ValueError("生成任务清单为空、数量不符或任务编号重复。")
    if any(task.get("progress") != "succeeded" for task in rows):
        raise ValueError("生成任务清单中有未成功的任务。")

    seen = set()
    events = []
    for task, begin, finish in _SLOT.findall(log):
        try:
            task_id = UUID(task)
        except ValueError:
            # 混合日志中的无效编号不参与统计。本轮任务仍须逐一匹配执行记录。
            continue
        if task_id not in tasks:
            continue
        a, b = _timestamp(begin), _timestamp(finish)
        if task_id in seen or b <= a:
            raise ValueError("处理器日志有重复任务或错误的起止时间。")
        seen.add(task_id)
        events.extend(((a, 1), (b, -1)))
    if tasks != seen:
        raise ValueError("处理器日志缺少本轮的任务，请等全部任务结束后再核对。")

    # 保守地检查整个客户端运行期，含预检、预热和最后一批请求的收尾。
    previous = start
    active = peak = 0
    gaps = []
    for instant, change in sorted(events + [(end, 0)]):
        if active == 0 and previous < instant and previous < end:
            gaps.append([previous.isoformat(), min(instant, end).isoformat()])
        active += change
        peak = max(peak, active)
        previous = max(previous, instant)
    return {
        "tasks": len(tasks), "peak_concurrency": peak, "window_seconds": (end - start).total_seconds(),
        "gaps": gaps, "passed": not gaps and peak <= generation["max_concurrency"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for file in ("generation", "summary", "slots"):
        parser.add_argument(file, type=Path)
    args = parser.parse_args()
    result = check_window(
        json.loads(args.generation.read_text(encoding="utf-8-sig")),
        json.loads(args.summary.read_text(encoding="utf-8-sig")),
        args.slots.read_text(encoding="utf-8-sig"),
    )
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["passed"] else 1)
