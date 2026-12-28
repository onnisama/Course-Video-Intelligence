"""#77 可选的无头浏览器走查。仅在测试进程中提供合成审核稿，使用实际的预览和字幕保存路由。"""

from datetime import UTC, datetime
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlparse
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from app import auth_routes, generation_worker, models, subtitle_review
from app.main import create_app
from tests.test_subtitle_review import ORIGIN, prepare, read, review_schema

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def review_page(case):
    video, = read(case, "videos")
    rows = sorted(read(case, "subtitle_segments"), key=lambda item: item["sequence_no"])
    lines = [subtitle_review.Segment.model_validate(row).model_dump(mode="json") for row in rows]
    chapters = [{
        "chapter_id": "77777777-7777-4777-8777-777777777777", "sequence_no": 1,
        "title": "软件测试与边界值", "summary": "介绍软件测试的目的，并引出边界值测试。",
        "start_seconds": 0, "end_seconds": 12, "confirmation": "pending", "version": 1,
    }]
    return {
        "video": {
            "video_id": str(case.video), "title": video["title"], "video_status": video["video_status"],
            "duration_seconds": 12, "content_version": video["content_version"], "published_at": None,
        },
        "generation": {"progress": "succeeded", "attempt_no": 1, "failure_reason": None,
                       "finished_at": "2026-12-24T05:00:00Z"},
        "subtitle_segments": {"items": lines, "page": 1, "page_size": 200, "total": 2},
        "chapters": {"items": chapters, "page": 1, "page_size": 200, "total": 1},
        "unconfirmed": {"subtitle_segment": 2, "chapter": 1},
        "last_submission": None,
        "revisions": [
            {"revision_id": str(log["revision_id"]), "action": "edit", "target_type": "subtitle_segment",
             "target_id": str(log["segment_id"]), "operator": "demo_ta", "operated_at": log["operated_at"].isoformat()}
            for log in read(case, "revision_logs")
        ],
    }


def seed(case, folder):
    media = folder / str(case.course) / f"{case.video}.mp4"
    media.parent.mkdir()
    subprocess.run([
        "ffmpeg", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=10",
        "-t", "12", "-an", "-c:v", "libx264", "-movflags", "+faststart", str(media),
    ], check=True, timeout=30)
    with case.engine.begin() as db:
        db.execute(case.tables["videos"].update().values(
            title="软件测试示例" + "abc" * 30, video_status="pending_review", content_version=0,
            duration_seconds=12, published_at=None,
        ))
        table = case.tables["subtitle_segments"]
        db.execute(table.update().values(
            text="今天介绍软件测试的目的。", start_seconds=0, end_seconds=5, version=1, confirmation="pending",
        ))
        db.execute(table.insert().values(
            segment_id=uuid4(), video_id=case.video, generation_task_id=case.batch, sequence_no=2,
            text="我们用一个例子说明边界值测试。", start_seconds=5, end_seconds=12,
            version=1, confirmation="pending", updated_at=datetime.now(UTC),
        ))


def route_test_page(route, client, case):
    request = route.request
    if not request.url.startswith(ORIGIN + "/"):
        return route.abort()
    path = urlparse(request.url).path
    if not path.startswith("/api/"):
        asset = (DIST / (path.lstrip("/") or "index.html")).resolve()
        if asset.is_relative_to(DIST) and asset.is_file():
            return route.fulfill(path=asset)
        return route.abort()
    if path == "/api/auth/me":
        return route.fulfill(json={"id": str(case.ta.id), "username": "demo_ta"})
    if path == "/api/courses":
        return route.fulfill(json={"items": [{"id": str(case.course), "title": "软件测试基础", "role": "ta"}]})
    if path == f"/api/courses/{case.course}/videos/{case.video}/review":
        return route.fulfill(json=review_page(case))
    headers = {key: value for key, value in request.headers.items() if key in ("range", "origin", "content-type")}
    response = client.request(request.method, path, content=request.post_data, headers=headers)
    route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)


def walk_through(page):
    page.goto(ORIGIN)
    page.get_by_role("button", name="查看视频 软件测试基础").click()
    review_button = page.get_by_role("button", name="校对内容：软件测试示例")
    review_button.click()
    page.get_by_role("button", name="定位到 5 秒").click()
    page.wait_for_function("Math.abs(document.querySelector('video').currentTime - 5) < 0.1")
    assert page.locator(".active").get_attribute("data-index") == "1"
    page.get_by_text("正在跟随", exact=True).wait_for()
    assert page.locator(".viewport").evaluate("el => el === document.activeElement")
    page.keyboard.press("Space")
    page.wait_for_function("!document.querySelector('video').paused")
    page.keyboard.press("Space")
    page.wait_for_function("document.querySelector('video').paused")
    page.get_by_role("button", name="定位到 0 秒").click()
    page.get_by_role("button", name="校对", exact=True).first.click()
    corrected = "今天我们来介绍软件测试的主要目的。"
    page.get_by_label("字幕文本").fill(corrected)
    page.get_by_text("未保存", exact=True).wait_for()
    page.get_by_role("button", name="刷新审核稿").click()
    page.get_by_text("保留了本地输入", exact=False).wait_for()
    page.get_by_role("button", name="定位到 5 秒").click()
    page.get_by_role("button", name="重听原声").click()
    page.wait_for_function("document.querySelector('video').currentTime === 0")
    page.get_by_role("button", name="正在编辑").click()
    assert page.get_by_label("字幕文本").input_value() == corrected
    page.get_by_role("button", name="保存修改").click()
    page.get_by_text("保存成功 · 本句第 2 版", exact=True).wait_for()
    page.get_by_text("审核记录 · 1 条", exact=False).wait_for()
    assert page.locator("summary").evaluate("el => el.getBoundingClientRect().bottom <= innerHeight")
    page.get_by_role("button", name="‹ 视频列表").click()
    review_button.click()
    page.get_by_text(corrected).wait_for()
    page.get_by_text("人工已修订", exact=False).wait_for()
    assert page.locator(".active .badge").all_text_contents() == ["AI 生成", "人工已修订", "待审核"]
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.locator("video").evaluate("el => el.getBoundingClientRect().top <= 52")
    assert page.locator(".active").evaluate("el => el.getBoundingClientRect().bottom <= innerHeight")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator(".title-toggle").click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator(".title-toggle").click()
    page.set_viewport_size({"width": 768, "height": 768})
    page.locator(".viewport").focus()
    page.keyboard.press("End")
    page.wait_for_function("""() => {
        const el = document.activeElement
        const bounds = el.getBoundingClientRect()
        return el.closest('[data-index="1"]') && bounds.top >= 0 && bounds.bottom <= innerHeight
    }""")
    page.get_by_role("button", name="章节摘要").click()
    page.get_by_text("软件测试与边界值", exact=False).first.wait_for()
    assert not page.get_by_role("button", name="发布视频").count()


def run():
    from playwright.sync_api import sync_playwright

    engine = sa.create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    try:
        with pytest.MonkeyPatch.context() as patch, TemporaryDirectory() as tmp, sync_playwright() as pw:
            patch.setattr(models, "metadata", review_schema())
            models.metadata.create_all(engine)
            case = prepare(engine)
            seed(case, Path(tmp))
            patch.setenv("VIDEO_STORAGE_DIR", tmp)
            patch.setattr(generation_worker, "get_engine", lambda: engine)
            patch.setattr(auth_routes, "require_authenticated_session",
                          lambda _: auth_routes.AuthenticatedSession(case.ta, engine))
            with TestClient(create_app(), base_url=ORIGIN) as client:
                browser = pw.chromium.launch(channel="chrome", headless=True)
                page = browser.new_page(viewport={"width": 1366, "height": 768})
                page.route("**/*", lambda route: route_test_page(route, client, case))
                walk_through(page)
                browser.close()
                assert len(read(case, "revision_logs")) == 1
                print("定位、空格播放、草稿重读、保存、审核记录、窄屏布局和键盘导航通过。")
    finally:
        engine.dispose()


if __name__ == "__main__":
    run()
