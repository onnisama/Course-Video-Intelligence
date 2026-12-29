"""#13 / X-06 可选浏览器验收。构建前端后显式运行 pytest -s tests/playback_browser.py。"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
from threading import Thread

from fastapi.staticfiles import StaticFiles
from playwright.sync_api import sync_playwright
import pytest
import uvicorn

from tests.test_generation_playback import FAULTS, generation_outage

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


@contextmanager
def _serve(app):
    """复用教师端已启动的应用。只在本机临时端口提供构建产物及真实 API。"""
    app.mount("/", StaticFiles(directory=DIST, html=True))
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning", ws="none"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            worker.join(timeout=8)
            assert not worker.is_alive()


def _playing_time(page, after):
    page.wait_for_function(
        """after => {
          const v = document.querySelector('video')
          return v && !v.error && !v.seeking && !v.paused && v.currentTime > after
        }""", arg=after, timeout=6000,
    )
    return round(page.locator("video").evaluate("v => v.currentTime"), 3)


def _walk(page, base, case, evidence):
    page.goto(base)
    page.get_by_label("账号", exact=True).fill(case.student)
    page.get_by_label("密码", exact=True).fill(case.password)
    page.get_by_role("button", name="登录", exact=True).click()
    course = f"{base}/api/courses/{case.course_id}"
    with page.expect_response(course + "/published-videos") as listing:
        page.get_by_role("link", name="进入课程").click()
    assert listing.value.status == 200
    assert [item["video_id"] for item in listing.value.json()["items"]] == [str(case.published)]
    entry = page.get_by_role("list", name="已发布课程视频合集").get_by_role("button")
    entry.wait_for()
    assert entry.get_attribute("data-video-id") == str(case.published)
    playback = f"{course}/videos/{case.published}/playback"
    with page.expect_response(playback) as media:
        entry.click()
    assert media.value.status == 206 and media.value.request.resource_type == "media"
    assert media.value.headers["content-type"] == "video/mp4"
    video = page.locator("video")
    start = _playing_time(page, 0.1)
    before = _playing_time(page, start + 1)
    assert video.evaluate("v => v.videoWidth > 0 && v.videoHeight > 0")
    video.hover()
    if evidence:
        page.screenshot(path=evidence / "playing.png")

    # 在固定视口下拖动桌面 Chrome 的原生进度条，不能用修改 currentTime 代替学生操作。
    video.evaluate("v => v.addEventListener('seeked', () => { window.seekDone = true }, {once: true})")
    box = video.bounding_box()
    y = box["y"] + box["height"] - 20
    page.mouse.move(box["x"] + box["width"] * 0.15, y)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.65, y, steps=12)
    page.mouse.up()
    page.wait_for_function("() => window.seekDone === true", timeout=3000)
    after = _playing_time(page, before + 3)
    assert 6 < after < 10
    end = _playing_time(page, after + 1)
    assert video.evaluate("v => !v.error && !v.ended")
    if evidence:
        page.screenshot(path=evidence / "after-seek.png")

    # 复用当前浏览器会话直接访问草稿，不能仅依赖列表隐藏。
    hidden = page.request.get(f"{course}/videos/{case.draft}/playback", headers={"Range": "bytes=0-31"})
    assert hidden.status == 404 and hidden.json()["detail"]["code"] == "VIDEO_NOT_FOUND"
    return {
        "published_count": len(listing.value.json()["items"]), "playback": media.value.status,
        "content_range": media.value.headers["content-range"], "seeked": True,
        "seconds_before_seek": [start, before], "seconds_after_seek": [after, end], "draft": hidden.status,
    }


@pytest.mark.postgres
@pytest.mark.parametrize("fault", FAULTS)
def test_student_playback_in_chrome(postgres_engine, tmp_path, monkeypatch, fault):
    output = os.environ.get("CVI_PLAYBACK_EVIDENCE")
    evidence = Path(output) / fault if output else None
    if evidence:
        evidence.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as player:
        browser = player.chromium.launch(channel="chrome", headless=True, args=["--mute-audio"])
        try:
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            page.set_default_timeout(8000)
            with generation_outage(postgres_engine, tmp_path, monkeypatch, fault) as case, _serve(case.app) as base:
                result = _walk(page, base, case, evidence)
            result.update(fault=fault, chrome=browser.version)
            print(json.dumps(result))
            if evidence:
                (evidence / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        finally:
            browser.close()
