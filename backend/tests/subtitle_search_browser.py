"""#28–#32 学生端浏览器走查。先构建 frontend/dist，再在 backend 运行 python -m tests.subtitle_search_browser。

需要 Python Playwright、Chrome 和 ffmpeg。所有请求均由本地夹具响应，验证前端交互，不替代后端验权测试。
设置 CVI_SEARCH_EVIDENCE 指定可选截图目录。
"""

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from playwright.sync_api import expect, sync_playwright

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
ORIGIN = "http://127.0.0.1:5173"
COURSE = str(UUID(int=1, version=4))
BASE = f"/api/courses/{COURSE}"
VIDEOS = [
    {"video_id": str(UUID(int=i, version=4)), "title": title, "video_status": "published", "duration_seconds": None if i == 2 else 12}
    for i, title in enumerate(("软件测试基础", "边界值练习"), 2)
]
KEYWORD = "边界"
PAYLOAD = '<img src=x onerror="window.unsafeSubtitle=1">'
LATEST = 8.125


def _fixtures():
    """第一页是视频一的 20 条字幕，第二页是视频二唯一的字幕。"""
    samples = [
        "边界值分析关注输入范围的上下边界。",
        "先找出有效区间，再选择边界两侧的值。",
        "用最低分和最高分来说明边界测试。",
    ]
    hits, responses = [], {}
    for video, count in zip(VIDEOS, (20, 1), strict=True):
        lines = []
        for i in range(count):
            start = i / 2 if count > 1 else 2
            text = samples[i] if i < len(samples) else f"第 {i + 1} 处边界"
            if count == 1:
                text = "如何判断边界值是否有效？"
            elif i == count - 1:
                text += PAYLOAD
            segment = str(UUID(int=100 + len(hits), version=4))
            lines.append(dict(segment_id=segment, text=text, start_seconds=start, end_seconds=start + 0.5))
            hits.append(dict(video_id=video["video_id"], video_title=video["title"],
                             segment_id=segment, text=text, start_seconds=start))
        for i, line in enumerate(lines):
            path = f"{BASE}/videos/{video['video_id']}/subtitle-segments/{line['segment_id']}"
            responses[path + "/context"] = dict(video_id=video["video_id"], hit_segment_id=line["segment_id"],
                                                items=lines[max(0, i - 1):i + 2])
    return hits, responses


def _playback(route, media):
    """Chrome 在 metadata 到达后定位需要可 Range 读取的媒体。"""
    data = media.read_bytes()
    offset = route.request.headers.get("range")
    if not offset:
        return route.fulfill(body=data, content_type="video/mp4", headers={"Accept-Ranges": "bytes"})
    start, _, end = offset.removeprefix("bytes=").partition("-")
    lo, hi = int(start), min(int(end) if end else len(data) - 1, len(data) - 1)
    return route.fulfill(status=206, body=data[lo:hi + 1], content_type="video/mp4", headers={
        "Accept-Ranges": "bytes", "Content-Range": f"bytes {lo}-{hi}/{len(data)}",
    })


def _walk(page, media, width):
    hits, responses = _fixtures()
    first = f"{BASE}/videos/{VIDEOS[0]['video_id']}"
    second = f"{BASE}/videos/{VIDEOS[1]['video_id']}"
    first_position = f"{first}/subtitle-segments/{hits[0]['segment_id']}/position"
    position = f"{second}/subtitle-segments/{hits[-1]['segment_id']}/position"
    responses.update({
        "/api/auth/me": {"id": str(UUID(int=9, version=4)), "username": "demo_student"},
        "/api/health": {"status": "ok"},
        BASE: {"id": COURSE, "title": "软件测试与质量保障", "role": "student"},
        BASE + "/published-videos": {"items": VIDEOS},
        position: {"segment_id": hits[-1]["segment_id"], "start_seconds": LATEST},
        first_position: {"segment_id": hits[0]["segment_id"], "start_seconds": 3},
    })
    queries = []
    revoked = withdrawn = offline = playlist_error = False

    def respond(route):
        request = route.request
        if request.method != "GET" or not request.url.startswith(ORIGIN + "/"):
            return route.abort()
        url = urlsplit(request.url)
        path = url.path
        if not path.startswith("/api/"):
            asset = (DIST / (path.lstrip("/") or "index.html")).resolve()
            return route.fulfill(path=asset) if asset.is_relative_to(DIST) and asset.is_file() else route.abort()
        if revoked and path.startswith(BASE):
            return route.fulfill(status=403, json={"detail": {"code": "FORBIDDEN"}})
        if path == BASE + "/published-videos" and playlist_error:
            return route.fulfill(status=503, json={"detail": {"code": "VIDEO_SERVICE_UNAVAILABLE"}})
        if path == BASE + "/subtitle-search":
            q = parse_qs(url.query)
            keyword, number = q["keyword"][0], int(q["page"][0])
            queries.append((keyword, number))
            size = int(q["page_size"][0])
            results = [hit for hit in hits if keyword in hit["text"]]
            return route.fulfill(json=dict(items=results[(number - 1) * size:number * size],
                                           page=number, page_size=size, total=len(results)))
        if path == first_position and withdrawn:
            return route.fulfill(status=404, json={"detail": {"code": "VIDEO_NOT_FOUND"}})
        if path == second + "/playback" and offline:
            return route.fulfill(status=503, body=b"")
        if path in (first + "/playback", second + "/playback"):
            return _playback(route, media)
        return route.fulfill(json=responses[path]) if path in responses else route.abort()

    def capture(name):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if folder := os.getenv("CVI_SEARCH_EVIDENCE"):
            Path(folder).mkdir(exist_ok=True, parents=True)
            page.screenshot(path=Path(folder) / f"search-{width}-{name}.png", animations="disabled")

    def search(value):
        box.fill(value)
        page.get_by_role("button", name="搜索", exact=True).click()

    def context(row, expected, index):
        row.get_by_text("展开上下文", exact=True).click()
        lines = row.locator("ol.context-list > li")
        expect(lines).to_have_count(len(expected))
        for i, item in enumerate(expected):
            expect(lines.nth(i)).to_contain_text(item["text"])
        expect(lines.filter(has_text="命中字幕")).to_have_count(1)
        expect(lines.nth(index)).to_contain_text("命中字幕")

    page.route("**/*", respond)
    page.goto(f"{ORIGIN}/?course={COURSE}")
    expect(page.get_by_role("list", name="已发布课程视频合集")).to_be_visible()
    switch = page.get_by_text("字幕搜索", exact=True).first
    switch.click()
    box = page.locator('input[type="search"]')
    rows = page.locator("li.search-hit")
    search(" \u3000 ")
    expect(page.get_by_text("请输入关键词", exact=True)).to_be_visible()
    assert not queries
    search("无匹配示例")
    expect(page.get_by_text("未找到匹配字幕", exact=True)).to_be_visible()
    search(KEYWORD)
    expect(rows).to_have_count(20)
    expect(rows.first).to_contain_text(VIDEOS[0]["title"])
    expect(rows.last).to_contain_text(PAYLOAD)
    expect(rows.first.locator("mark")).to_have_count(2)
    for i, sample, index in ((0, hits[:2], 0), (1, hits[:3], 1), (19, hits[18:20], 1)):
        context(rows.nth(i), sample, index)
        if i == 0:
            capture("context")
        if i == 19:
            assert not rows.locator("img").count() and not page.evaluate("window.unsafeSubtitle")
        rows.nth(i).get_by_text("收起上下文", exact=True).click()

    # 修订后，第 4 条按起点排在第 1、2 条之间，不能按列表相邻关系拼接。
    revised = f"{first}/subtitle-segments/{hits[3]['segment_id']}/context"
    moved = dict(responses[revised]["items"][1], text="修订后的边界条件", start_seconds=0.25)
    head = responses[first_position.replace("/position", "/context")]["items"]
    responses[revised]["items"] = [head[0], moved, head[1]]
    context(rows.nth(3), responses[revised]["items"], 1)
    rows.nth(3).get_by_text("收起上下文", exact=True).click()
    expect(rows.nth(3)).to_contain_text(moved["text"])
    expect(rows.nth(3).locator(".hit-time")).to_contain_text("0:00.250")
    page.get_by_text("下一页", exact=True).click()
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text(VIDEOS[1]["title"])
    context(rows, hits[-1:], 0)
    capture("single")
    page.get_by_text("上一页", exact=True).click()
    expect(rows).to_have_count(20)
    page.get_by_text("下一页", exact=True).click()
    expect(rows).to_have_count(1)
    assert queries == [("无匹配示例", 1), (KEYWORD, 1), (KEYWORD, 2), (KEYWORD, 1), (KEYWORD, 2)]

    # 结果页的旧时间为 2 秒。捕获浏览器真正 seeked 的瞬间，避免播放继续推进造成误差。
    page.evaluate("""document.addEventListener('seeked', e => {
        e.target.pause(); window.searchSeek = e.target.currentTime
    }, {capture: true, once: true})""")
    with page.expect_response(ORIGIN + position):
        rows.locator("button.hit-time").click()
    page.wait_for_function("Number.isFinite(window.searchSeek)")
    actual = page.evaluate("window.searchSeek")
    assert abs(actual - LATEST) <= 1, actual
    assert page.locator("video").evaluate("v => v.currentSrc") == ORIGIN + second + "/playback"
    expect(rows.locator("button.hit-time")).to_contain_text("0:08.125")
    capture("position")

    # 另一个视频的目录时长未知，真实媒体时长 12 秒。在新目标验证前保留原播放位置。
    page.get_by_text("上一页", exact=True).click()
    expect(rows).to_have_count(20)
    responses[first_position]["start_seconds"] = 13
    rows.first.locator(".hit-time").click()
    expect(rows.first).to_contain_text("时间点无效，无法跳转")
    player = page.locator("video")
    expect(player).to_have_count(1)
    assert player.evaluate("v => v.currentSrc") == ORIGIN + second + "/playback"
    assert abs(player.evaluate("v => v.currentTime") - LATEST) < 0.1
    responses[first_position]["start_seconds"] = 3
    rows.first.locator(".hit-time").click()
    page.wait_for_function("""path => {
        const v = document.querySelector('video')
        return v && v.currentSrc === path && !v.seeking && v.paused && Math.abs(v.currentTime - 3) < 0.1
    }""", arg=ORIGIN + first + "/playback")
    expect(page.locator(".stage-bar .video-duration")).to_have_count(0)
    capture("switch")

    # 搜索结果页仍开着时，发布状态发生变化。旧视频、命中总数和播放器都应立即清除。
    withdrawn = True
    responses[BASE + "/published-videos"] = {"items": VIDEOS[1:]}
    with page.expect_response(ORIGIN + BASE + "/published-videos"):
        rows.first.locator(".hit-time").click()
    expect(page.get_by_text("该视频或内容暂不可用", exact=True)).to_be_visible()
    expect(page.locator("video, li.search-hit")).to_have_count(0)
    expect(page.get_by_text("找到 21 条字幕", exact=True)).to_have_count(0)
    # 合集播放失败后，服务恢复时可以直接点击同一视频的搜索命中重新定位。
    page.get_by_role("button", name="课程合集", exact=True).click()
    offline = True
    with page.expect_response(ORIGIN + BASE + "/published-videos"):
        page.get_by_role("list", name="已发布课程视频合集").get_by_role("button").click()
    expect(page.get_by_text("这段视频暂时无法播放", exact=True)).to_be_visible()
    offline = False
    switch.click()
    search("如何判断")
    expect(rows).to_have_count(1)
    rows.locator(".hit-time").click()
    page.wait_for_function("""([path, seconds]) => {
        const v = document.querySelector('video')
        return v && v.currentSrc === path && !v.seeking && v.paused && Math.abs(v.currentTime - seconds) < 0.1
    }""", arg=[ORIGIN + second + "/playback", LATEST])
    expect(player).to_be_visible()
    revoked = True
    with page.expect_response(lambda r: r.status == 403 and r.url.startswith(ORIGIN + BASE)):
        rows.first.get_by_text("展开上下文", exact=True).click()
    expect(page.get_by_text("此课程当前不可访问", exact=True)).to_be_visible()
    expect(page.locator("video, li.search-hit, ol.context-list")).to_have_count(0)
    capture("revoked")

    # 最后一条视频下架。503 不代表合集为空，重试时收到成功响应才能显示空列表。
    revoked = False
    playlist = BASE + "/published-videos"
    responses[playlist] = {"items": VIDEOS[:1]}
    page.reload()
    switch.click()
    search("边界值分析")
    expect(rows).to_have_count(1)
    playlist_error = True
    with page.expect_response(ORIGIN + playlist) as refresh:
        rows.locator(".hit-time").click()
    assert refresh.value.status == 503
    expect(page.get_by_text("该视频暂不可用，课程视频列表刷新失败。", exact=True)).to_be_visible()
    expect(page.get_by_text("这门课程还没有已发布的视频", exact=False)).to_have_count(0)
    expect(page.locator("video, li.search-hit")).to_have_count(0)
    capture("retry")
    playlist_error = False
    responses[playlist] = {"items": []}
    with page.expect_response(ORIGIN + playlist) as retry:
        page.get_by_role("button", name="重新检查课程视频").click()
    assert retry.value.status == 200
    expect(page.get_by_text("暂无已发布视频", exact=True)).to_be_visible()

    # 合集取流失败后，复查发现选中项已下架。保留原因，改选可用视频后移除提示。
    responses[playlist] = {"items": VIDEOS}
    page.reload()
    choices = page.get_by_role("list", name="已发布课程视频合集").get_by_role("button")
    expect(choices).to_have_count(2)
    offline = True
    responses[playlist] = {"items": VIDEOS[:1]}
    with page.expect_response(ORIGIN + playlist):
        choices.last.click()
    notice = page.get_by_text("该视频暂不可用，请选择其他视频", exact=True)
    expect(notice).to_be_visible()
    expect(choices).to_have_count(1)
    expect(page.locator("video")).to_have_count(0)
    choices.click()
    expect(page.locator("video")).to_be_visible()
    expect(notice).to_have_count(0)
    offline = False
    responses[playlist] = {"items": VIDEOS}
    _chapter_navigation(page, responses, second, capture)
    print(f"{width}px: 检索、定位、播放恢复、旧时长、章节高亮与多视频下架重试通过，seeked={actual:.3f}s")


def _chapter_navigation(page, responses, video_path, capture):
    """从字幕进入视频，再用同一个播放器定位修订后的章节。"""
    # 合集中的旧时长仅 1 秒。字幕 8.125 秒、章节 1.125 秒均在实际媒体范围内。
    playlist = BASE + "/published-videos"
    responses[playlist] = {"items": [VIDEOS[0], dict(VIDEOS[1], duration_seconds=1)]}
    chapter_id = str(UUID(int=301, version=4))
    directory = video_path + "/chapters"
    position = directory + "/" + chapter_id + "/position"
    chapter = dict(chapter_id=chapter_id, sequence_no=1, title="边界练习", summary="从零开始",
                   start_seconds=0, end_seconds=6, ai_generated=True, confirmation="confirmed")
    responses[directory] = {"video_id": VIDEOS[1]["video_id"], "items": [chapter]}
    responses[position] = {"chapter_id": chapter_id, "start_seconds": 1.125}
    page.reload()
    chapters = page.get_by_role("button", name="章节目录", exact=True)
    search = page.get_by_role("button", name="字幕搜索", exact=True)

    def jump_from_search():
        page.get_by_role("searchbox").fill("如何判断")
        page.get_by_role("button", name="搜索", exact=True).click()
        page.locator(".hit-time").click()
        page.wait_for_function("""s => {
            const v = document.querySelector('video')
            return v && v.paused && !v.seeking && v.currentTime === s && v.offsetWidth > 0
        }""", arg=LATEST)

    chapters.click()
    expect(page.get_by_role("button", name="选择视频", exact=True)).to_be_visible()
    search.click()
    jump_from_search()
    expect(page.locator(".stage-bar .video-duration")).to_have_text("0:12")
    page.evaluate("window.originalPlayer = document.querySelector('video')")
    chapters.click()
    jump = page.locator("button.jump")
    expect(jump).to_contain_text("0:00")
    expect(jump).not_to_have_attribute("aria-current", "true")
    chapter["start_seconds"] = 1.125
    with page.expect_response(ORIGIN + directory):
        jump.click()
    expect(jump).to_have_attribute("aria-current", "true")
    expect(jump.locator(".timestamp")).to_have_text("0:01")
    assert page.evaluate("""() => {
        const v = document.querySelector('video')
        return v === window.originalPlayer && v.paused && !v.seeking && v.currentTime === 1.125
    }""")
    capture("chapter")
    _check_chapter_boundaries(page, jump)
    page.locator("video").evaluate("v => v.currentTime = 6")
    expect(jump).not_to_have_attribute("aria-current", "true")

    # 切到搜索后再释放更早的章节响应，不能覆盖刚选中的字幕。
    pending = []
    page.route(ORIGIN + position, lambda route: pending.append(route), times=1)
    with page.expect_request(ORIGIN + position):
        jump.click()
    search.click()
    jump_from_search()
    pending[0].fulfill(json=responses[position])
    responses[directory]["items"] = []
    chapters.click()
    expect(page.get_by_text("当前视频暂无章节", exact=True)).to_be_visible()
    expect(page.locator("video")).to_have_count(1)
    assert page.evaluate("window.originalPlayer.currentTime") == LATEST

    # 多视频课程中章节面板随视频下架而卸载。刷新失败后由课程页重试，不能展示未核实的剩余列表。
    responses[directory]["items"] = [chapter]
    page.get_by_role("button", name="课程合集", exact=True).click()
    choices = page.get_by_role("list", name="已发布课程视频合集").get_by_role("button")
    expect(choices).to_have_count(2)
    chapters.click()
    page.route(ORIGIN + position, lambda route: route.fulfill(
        status=404, json={"detail": {"code": "VIDEO_NOT_FOUND"}}), times=1)
    page.route(ORIGIN + playlist, lambda route: route.fulfill(
        status=503, json={"detail": {"code": "VIDEO_SERVICE_UNAVAILABLE"}}), times=1)
    with page.expect_response(ORIGIN + playlist) as refresh:
        jump.click()
    assert refresh.value.status == 503
    expect(page.get_by_role("alert")).to_contain_text("课程视频列表刷新失败")
    expect(page.locator("video, button.jump, .playlist-item")).to_have_count(0)
    capture("chapter-refresh-failure")
    responses[playlist] = {"items": VIDEOS[:1]}
    with page.expect_response(ORIGIN + playlist) as retry:
        page.get_by_role("button", name="重新检查课程视频", exact=True).click()
    assert retry.value.status == 200
    expect(choices).to_have_count(1)
    expect(choices).to_contain_text(VIDEOS[0]["title"])
    expect(page.locator("video, button.jump")).to_have_count(0)


def _check_chapter_boundaries(page, jump):
    """暂停或结束可先于下一次进度通知。仅派发待测事件，在浏览器异步派发 seeked 前检查高亮。"""
    player = page.locator("video")
    for event, seconds in (("pause", 6), ("ended", 12)):
        player.evaluate("v => v.currentTime = 2")
        page.wait_for_function("!window.originalPlayer.seeking")
        expect(jump).to_have_attribute("aria-current", "true")
        highlighted = player.evaluate("""async (v, [event, time]) => {
            v.currentTime = time
            v.dispatchEvent(new Event(event))
            await Promise.resolve()
            return !!document.querySelector('button.jump[aria-current=true]')
        }""", [event, seconds])
        assert not highlighted, f"{event} 后仍高亮上一个区间"
    player.evaluate("v => v.currentTime = 2")
    expect(jump).to_have_attribute("aria-current", "true")


def run():
    if not (DIST / "index.html").exists():
        raise RuntimeError("请先在 frontend 运行 pnpm run build")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        media = Path(tmp) / "sample.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=12",
            "-t", "12", "-an", "-c:v", "libx264", "-movflags", "+faststart", str(media),
        ], check=True, timeout=30)
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--mute-audio"])
        try:
            for width, height in ((1366, 768), (390, 844)):
                page = browser.new_page(viewport={"width": width, "height": height}, locale="zh-CN")
                page.set_default_timeout(6000)
                _walk(page, media, width)
                page.close()
        finally:
            browser.close()


if __name__ == "__main__":
    run()
