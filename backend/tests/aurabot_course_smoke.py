"""通过演示入口验证 #126。媒体需使用合成样片，脚本会实际触发 QQ 通知。"""

import argparse
import json
import os
from pathlib import Path
import time

import httpx

_AUTHORIZATION = {
    "services": ["asr", "llm"], "data_categories": ["audio", "subtitle_text"],
    "recipients": {"asr": "bailian", "llm": "tongji"}, "purpose": "subtitle_and_chapter_generation",
}


def login(client: httpx.Client, username: str, password: str) -> None:
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, (username, response.status_code)


def start_generation(client: httpx.Client, course_id: str, source: Path) -> tuple[str, str]:
    with source.open("rb") as media:
        upload = client.post(f"/api/courses/{course_id}/videos", files={"file": (source.name, media, "video/mp4")})
    assert upload.status_code == 201, upload.status_code
    video = f"/api/courses/{course_id}/videos/{upload.json()['video_id']}"
    authorize = client.post(f"{video}/processing-authorization", json=_AUTHORIZATION)
    assert authorize.status_code == 201, authorize.status_code
    generation = f"{video}/generation"
    started = client.post(generation)
    assert started.status_code == 202, started.status_code
    task_id = started.json()["task_id"]
    print(json.dumps({"started": task_id, "video": video}), flush=True)
    return generation, task_id


def wait_for_result(client: httpx.Client, generation: str, task_id: str, timeout: int) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        response = client.get(generation)
        assert response.status_code == 200, response.status_code
        status = response.json()
        attempt = status["generation"]
        assert attempt["task_id"] == task_id
        if attempt["progress"] != "processing":
            return {"task_id": task_id, "progress": attempt["progress"], "video_status": status["video_status"]}
        time.sleep(2)
    raise TimeoutError(f"生成任务 {task_id} 在验收时限内仍处理中")


def run(origin: str, course_id: str, success_media: Path, failure_media: Path, timeout: int) -> None:
    password = os.environ["QQ_DEMO_TEST_PASSWORD"]
    with httpx.Client(base_url=origin, headers={"Origin": origin}, timeout=30, trust_env=False) as teacher:
        login(teacher, "teacher1", password)
        for sample, progress, video_status in (
            (success_media, "succeeded", "pending_review"), (failure_media, "failed", "draft"),
        ):
            path, task = start_generation(teacher, course_id, sample)
            result = wait_for_result(teacher, path, task, timeout)
            print(json.dumps(result), flush=True)
            assert (result["progress"], result["video_status"]) == (progress, video_status)
            if progress == "succeeded":
                review = path.removesuffix("/generation") + "/review"

    for account, expected in (("assistant1", 200), ("student1", 403), ("teacher2", 403)):
        with httpx.Client(base_url=origin, headers={"Origin": origin}, timeout=30, trust_env=False) as client:
            login(client, account, password)
            result = client.get(review)
            print(json.dumps({"account": account, "review_read": result.status_code}), flush=True)
            assert result.status_code == expected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("course_id")
    parser.add_argument("success_media", type=Path)
    parser.add_argument("failure_media", type=Path)
    parser.add_argument("--origin", default="http://127.0.0.1:18082")
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args()
    run(args.origin, args.course_id, args.success_media, args.failure_media, args.timeout)
