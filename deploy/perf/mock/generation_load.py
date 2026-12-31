"""在 #33 隔离栈的 backend 容器内，先准备干扰课，再错峰提交合成视频。"""

import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from uuid import UUID, uuid4

import httpx

_ORIGIN = "http://127.0.0.1:8000"
_TEACHER = "perf_teacher_01"
_PREFIX = "PERF33-生成干扰-"
_SCOPE = {
    "services": ["asr", "llm"], "data_categories": ["audio", "subtitle_text"],
    "recipients": {"asr": "bailian", "llm": "tongji"}, "purpose": "subtitle_and_chapter_generation",
}


def check_environment() -> None:
    # 不接受任意 URL、账号、文件或外部服务配置。只向容器自身的测试入口发送请求。
    required = {
        "PERF_MOCK_GENERATION": "1", "PERF_MOCK_PROCESSOR": "mock_generation:build_processor",
        "POSTGRES_HOST": "db", "POSTGRES_DB": "course_perf", "AUTH_COOKIE_NAME": "coursemind_perf_session",
    }
    external_settings = (
        "BAILIAN_API_KEY", "BAILIAN_WORKSPACE_ID", "TONGJI_AGI_API_KEY",
        "AURABOT_ORIGIN", "AURABOT_TOKEN", "AURABOT_DSH_COOKIE", "AURABOT_QQ_BINDINGS_PATH",
    )
    if any(os.getenv(key) != value for key, value in required.items()) or any(
        os.getenv(key) for key in external_settings
    ):
        raise RuntimeError("请使用 #33 默认隔离栈并开启本地 Mock，禁止使用真实服务配置。")
    if not os.getenv("PERF_TEST_PASSWORD"):
        raise RuntimeError("缺少隔离测试口令 PERF_TEST_PASSWORD。")


def _make_sample(path: Path, seconds: int) -> None:
    # 沿用 M-03 规格。生产镜像没有 tests/，直接调用镜像内的 FFmpeg。
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-n",
        "-f", "lavfi", "-i", f"color=c=0x1e293b:s=320x180:r=1:d={seconds}",
        "-f", "lavfi", "-i", "anullsrc=channel_layout=mono:sample_rate=48000",
        "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage",
        "-pix_fmt", "yuv420p", "-threads", "1", "-c:a", "aac", "-b:a", "16k",
        "-movflags", "+faststart", str(path),
    ], check=True, timeout=300)


def prepare(client: httpx.Client, count: int, seconds: int) -> dict:
    if not 1 <= count <= 24 or not 1 <= seconds <= 5700:
        raise ValueError("样片数须为 1–24，时长须为 1–5700 秒。")
    title = f"{_PREFIX}{uuid4().hex[:12]}"
    with TemporaryDirectory(prefix="perf33-") as folder:
        sample = Path(folder) / "silent.mp4"
        _make_sample(sample, seconds)
        course = client.post("/api/courses", json={"title": title}).raise_for_status().json()
        path = f"/api/courses/{course['id']}/videos"
        for i in range(count):
            with sample.open("rb") as source:
                uploaded = client.post(
                    path, files={"file": (f"silent-{i+1:02}.mp4", source, "video/mp4")},
                    data={"title": f"{title}-{i+1:02}"}, headers={"Idempotency-Key": uuid4().hex},
                ).raise_for_status().json()
            client.post(f"{path}/{uploaded['video_id']}/processing-authorization", json=_SCOPE).raise_for_status()
        return {"course_id": course["id"], "videos": count, "seconds": seconds, "bytes_each": sample.stat().st_size}


def _collect(client: httpx.Client, video: str, task_id: str, deadline: float) -> dict:
    while True:
        status = client.get(f"{video}/generation").raise_for_status().json()
        task = status["generation"]
        if not task or task["task_id"] != task_id:
            raise RuntimeError(f"任务已被替换 {task_id}")
        if task["progress"] != "processing":
            break
        if time.monotonic() >= deadline:
            raise TimeoutError(f"等待任务超时 {task_id}")
        time.sleep(2)
    if task["progress"] != "succeeded" or status["video_status"] != "pending_review":
        raise RuntimeError(f"生成任务未成功进入待审核 {task_id}")
    review = client.get(f"{video}/review").raise_for_status().json()
    segments = review["subtitle_segments"]["total"]
    chapters = review["chapters"]["total"]
    if not segments or not chapters or review["unconfirmed"] != {"subtitle_segment": segments, "chapter": chapters}:
        raise RuntimeError(f"待确认的字幕或章节不完整 {task_id}")
    elapsed = datetime.fromisoformat(task["finished_at"]) - datetime.fromisoformat(task["started_at"])
    return {**task, "elapsed_s": elapsed.total_seconds(), "video_id": review["video"]["video_id"],
            "video_status": status["video_status"], "segments": segments, "chapters": chapters}


def run(client: httpx.Client, course_id: UUID, interval: float) -> dict:
    if not math.isfinite(interval) or not 0 < interval <= 600:
        raise ValueError("错峰间隔须大于 0 且不超过 600 秒。")
    course = f"/api/courses/{course_id}"
    title = client.get(course).raise_for_status().json()["title"]
    if not title.startswith(_PREFIX):
        raise ValueError("拒绝在非生成干扰课程中派发任务。")
    items = client.get(f"{course}/videos").raise_for_status().json()["items"]
    if not 1 <= len(items) <= 24 or any(
        not item["title"].startswith(title + "-") or item["video_status"] != "draft" for item in items
    ):
        raise ValueError("请先准备一组独立的新草稿视频。")
    # 失败后视频仍是草稿。整批预检通过后才能开始派发，避免中途才发现旧任务。
    videos = []
    for item in items:
        video = f"{course}/videos/{item['video_id']}"
        status = client.get(f"{video}/generation").raise_for_status().json()
        if (status.get("video_status") != "draft" or "generation" not in status
                or status["generation"] is not None):
            raise ValueError(f"视频 {item['video_id']} 未通过新草稿检查，本批未派发。请重新准备样片。")
        videos.append(video)

    pending = []
    for video in videos:
        if pending:
            time.sleep(interval)
        task_id = client.post(f"{video}/generation").raise_for_status().json()["task_id"]
        print(f"perf33 submitted {task_id}", file=sys.stderr, flush=True)
        pending.append((video, task_id))
    deadline = time.monotonic() + 1800
    tasks = [_collect(client, path, task, deadline) for path, task in pending]
    return {
        "course_id": str(course_id), "interval_s": interval, "count": len(tasks), "tasks": tasks,
        "mock_delay_s": float(os.getenv("PERF_MOCK_DELAY_SECONDS") or 30),
        "max_concurrency": int(os.getenv("PERF_MOCK_MAX_CONCURRENCY") or 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    seed = commands.add_parser("prepare", help="新建独立干扰课，上传并授权合成视频")
    seed.add_argument("--count", type=int, default=5)
    seed.add_argument("--seconds", type=int, default=3600)
    drive = commands.add_parser("run", help="错峰提交，核对每个生成结果并输出 JSON")
    drive.add_argument("course_id", type=UUID)
    drive.add_argument("--interval", type=float, required=True, help="相邻两次派发间隔（秒）")
    args = parser.parse_args()
    check_environment()
    timeout = 420 if args.action == "prepare" else 15
    with httpx.Client(base_url=_ORIGIN, headers={"Origin": _ORIGIN}, trust_env=False, timeout=timeout) as client:
        client.post("/api/auth/login", json={
            "username": _TEACHER, "password": os.environ["PERF_TEST_PASSWORD"],
        }).raise_for_status()
        if args.action == "prepare":
            result = prepare(client, args.count, args.seconds)
        else:
            result = run(client, args.course_id, args.interval)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
