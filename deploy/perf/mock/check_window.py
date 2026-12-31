"""离线核对处理器执行区间与同一轮检索时间窗。只读测试产物，不连数据库。"""

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
from uuid import UUID

_SLOT = re.compile(r"perf33 task=(\S+) start=(\S+) end=(\S+) elapsed_s=")


def check_window(generation: dict, summary: dict, log: str) -> dict:
    """以实际持有执行槽的时间为准，排队时间和无关任务均不算作覆盖。"""
    meta = summary["meta"]
    start, end = (datetime.fromisoformat(meta[key]) for key in ("started_at_utc", "finished_at_utc"))
    tasks = {UUID(task["task_id"]) for task in generation["tasks"]}
    if end <= start or not tasks or len(tasks) != generation["count"]:
        raise ValueError("检索窗口或生成任务清单无效。")

    seen = set()
    events = []
    for task, begin, finish in _SLOT.findall(log):
        task_id = UUID(task)
        if task_id not in tasks:
            continue
        a, b = datetime.fromisoformat(begin), datetime.fromisoformat(finish)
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
