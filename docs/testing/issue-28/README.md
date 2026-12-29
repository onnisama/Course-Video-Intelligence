# 学生字幕搜索前端验收

2026-12-28，B 基于 `dev@95eeef9` 实现 [#28 课程检索](https://github.com/onnisama/Course-Video-Intelligence/issues/28)、[#29 命中列表](https://github.com/onnisama/Course-Video-Intelligence/issues/29) 和 [#30 上下文](https://github.com/onnisama/Course-Video-Intelligence/issues/30)。入口在学生播放页的「课程合集」旁。搜索覆盖当前课程的已发布视频，切换侧栏时保留播放器。

12 月 29 日同步 `dev@ea1fbcc` 后，按[接口设计 §5](../../design/接口设计说明.md#5-学生检索与观看v03-规划)接入 A 的检索和上下文接口、C 的定位接口。下文分别记录合成响应走查和真实后端联调。生产前端只请求同源服务。

## 三个接口如何衔接

下表中 `C` 代表 `/api/courses/{course_id}`，`S` 代表 `C/videos/{video_id}/subtitle-segments/{segment_id}`。路径参数均为 UUID。

| 提供方 | GET 路径 | B 的处理 |
| --- | --- | --- |
| A | `C/subtitle-search?keyword=…&page=1&page_size=20` | 读取 `items, page, page_size, total`。每条保留同一组 `video_id, video_title, segment_id, text, start_seconds`。空白不发请求，零条与服务不可用分别展示。 |
| A | `S/context` | 对照 `video_id, hit_segment_id`，按返回顺序展示同一视频的 1–3 条字幕。每项使用 `segment_id, text, start_seconds, end_seconds`。前后各最多一条，按 ID 标明命中项。 |
| C | `S/position`（[#31](https://github.com/onnisama/Course-Video-Intelligence/issues/31)） | 路径只传三个 ID。核对返回的 `segment_id`，用最新 `start_seconds` 和媒体时长检查起点，成功后暂停并定位。旧起点仅供展示，目标越界时保留原视频和播放位置。 |

[请求与响应校验](../../../frontend/src/subtitleSearchApi.ts)使用 `no-store`。换词、翻页、折叠、连续点击和关闭面板会废弃相应旧请求。401/403 清除结果、计数及播放器，404 清除失效结果并复查合集，409 保持播放位置，503 提示重试。

## 复跑前端走查

在仓库根目录执行。前端沿用项目的 Node 24 与 pnpm。浏览器走查另需 Python Playwright、Chrome 和可编码 H.264 的 FFmpeg，无需登录或外发媒体。

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm test
pnpm run typecheck
pnpm run build
cd ../backend
python -m tests.subtitle_search_browser
```

[走查脚本](../../../backend/tests/subtitle_search_browser.py)拦截测试浏览器的全部请求，生成临时 12 秒无声视频样片。设置 `CVI_SEARCH_EVIDENCE` 可指定截图目录。

| 检查 | 观察结果 |
| --- | --- |
| 单元测试与构建 | 同步 #124、#125（`dev@5dbb36d`）后，前端 247 项通过，含搜索初版 25 项和评审补充的 5 项。后端 890 项及 6 个子测试通过。类型检查、构建和 OpenAPI 校验通过。 |
| 1366×768 与 390×844 | 两个视口均无横向溢出。21 条结果分两页，重复命中只计一条。字幕内 HTML 原样显示。检查首条、中间、末条和单条字幕，并验证重审后第 4 条移到第 1、2 条之间的情况。 |
| 定位与失效 | 搜索页显示 2 秒，定位响应更新为 8.125 秒，两个视口的 `seeked` 均为 8.125 秒。跨视频的 13 秒目标超出 12 秒媒体时长，原位置保留。合法目标能切到另一个视频。撤回发布后 404 清理，随后撤权 403 清理。 |
| 播放失败后重试 | 模拟合集取流返回 503，复查片单仍有该视频。恢复服务后，直接点击同一视频的字幕命中，播放器保留新视频源并暂停在 8.125 秒。 |
| 合集刷新失败 | 唯一视频下架后，定位返回 404，刷新返回 503。页面显示刷新失败和重试按钮，清除失效结果。点击「重新检查课程视频」，收到 200 和空列表后才显示「暂无已发布视频」。 |
| 合集改选 | 取流失败且复查发现该视频已下架时，保留不可用提示。选择另一条可播放的视频后提示消失。 |
| 原有播放回归 | [#13 浏览器用例](../../../backend/tests/playback_browser.py)使用真实 FastAPI、隔离 PostgreSQL 17.12 与 Chrome 159，4 项通过。生成服务故障使用替身，播放请求返回 206，草稿返回 404。 |

[桌面搜索与上下文](search-1366-context.png) · [手机定位](search-390-position.png) · [手机撤权状态](search-390-revoked.png)

## 12 月 29 日真实接口联调

本地运行 FastAPI、PostgreSQL 17.12 和 Chrome 159，使用合成账号、字幕和 12 秒无声视频。[C 的三条评审意见](https://github.com/onnisama/Course-Video-Intelligence/pull/115#pullrequestreview-6525183164)在原前端 `8012bff` 均可复现。修订后分别在 `ea1fbcc` 和 `5dbb36d` 上复测，每轮在 1366×768 和 390×844 各验证下列四组场景，8 项均通过。并发顺序和数据库故障由本地测试脚本控制，上面的合成响应脚本可单独复跑。

| 场景 | 操作和结果 |
| --- | --- |
| 检索、上下文和最新定位 | 两个视频共 21 条可见命中，分页为 20 和 1。草稿与未确认字幕不计入总数，字面量 `%_` 命中 1 条。中间项返回 3 条上下文。保留显示 2 秒的结果，在隔离库把起点改为 8.125 秒，点击后取流返回 206，实测 `seeked` 为 8.125 秒。视频退回审核后定位返回 404，重搜只剩 20 条。撤权后上下文请求返回 403，页面清空结果和播放器。 |
| [旧上下文与新定位并发](live-390-race.png) | 先展开视频 A，随后点击视频 B，控制 A 的上下文先返回 404。清除失效结果和计数，B 的定位返回 200，播放器停在 B 的第 2 秒。 |
| [最后一条视频下架](live-390-refresh.png) | 定位返回 404 后，让列表查询失败一次，实际响应为 503。页面保留视频不可用提示和重试入口。恢复服务后重查返回 200，显示 1 条可用视频。 |
| [播放过程中下架](live-390-playlist.png) | 从合集选片，取流返回 404。列表复查成功且已排除所选视频，页面提示「该视频暂不可用，请选择其他视频」，其余视频仍可选。 |

## 版本验收补充场景

- 与 A 核对 [V3-01 至 V3-03](https://github.com/onnisama/Course-Video-Intelligence/blob/8d0188537aaf870ded54d354cd02b68302604d92/docs/testing/测试计划.md#L203-L205)。准备跨课、草稿、重审、未确认及已发布字幕，核对计数和分页仅涵盖可见命中。检查字面量 `%`、`_`、反斜杠，并验证同起点以 `sequence_no` 确定邻接顺序。
- 与 C 核对 B-06 / V3-04。保留旧搜索页，把同一片段从 118 秒修订到 121 秒再发布，按同一 ID 跳转。暂停状态下捕获 `seeked`，逐点误差不超过 1 秒。
- 联合复验 V3-07。在搜索与展开、定位、取流之间分别撤权或回退重审，核对真实响应、命中数、旧时间点和后续 Range 请求均符合权限要求。
