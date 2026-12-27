# 学生字幕搜索前端验收

2026-12-28，B 基于 `dev@95eeef9` 实现 [#28 课程检索](https://github.com/onnisama/Course-Video-Intelligence/issues/28)、[#29 命中列表](https://github.com/onnisama/Course-Video-Intelligence/issues/29) 和 [#30 上下文](https://github.com/onnisama/Course-Video-Intelligence/issues/30)。入口在学生播放页的「课程合集」旁。搜索覆盖当前课程的已发布视频，切换侧栏时保留播放器。

**验证范围**　基线没有 A、C 的三个 v0.3 路由或对应的 OpenAPI 操作。下表按[接口设计 §5](../../design/接口设计说明.md#5-学生检索与观看v03-规划)核对。生产前端只请求同源服务。浏览器走查使用本地合成响应和真实 Chrome 播放器。服务端授权、数据库查询及 A、C 的真接口联调待验证。

## 三个接口如何衔接

下表中 `C` 代表 `/api/courses/{course_id}`，`S` 代表 `C/videos/{video_id}/subtitle-segments/{segment_id}`。路径参数均为 UUID。

| 提供方 | GET 路径 | B 的处理 |
| --- | --- | --- |
| A | `C/subtitle-search?keyword=…&page=1&page_size=20` | 读取 `items, page, page_size, total`。每条保留同一组 `video_id, video_title, segment_id, text, start_seconds`。空白不发请求，零条与服务不可用分别展示。 |
| A | `S/context` | 对照 `video_id, hit_segment_id`，按返回顺序展示同一视频的 1–3 条字幕。每项使用 `segment_id, text, start_seconds, end_seconds`。前后各最多一条，按 ID 标明命中项。 |
| C | `S/position`（[#31](https://github.com/onnisama/Course-Video-Intelligence/issues/31)） | 路径只传三个 ID。核对返回的 `segment_id`，用最新 `start_seconds` 和媒体时长检查起点，成功后暂停并定位。旧起点仅供展示，目标越界时保留原视频和播放位置。 |

[请求与响应校验](../../../frontend/src/subtitleSearchApi.ts)使用 `no-store`。换词、翻页、折叠、连续点击和关闭面板会废弃相应旧请求。401/403 清除结果、计数及播放器，404 清除失效结果并复查合集，409 保持播放位置，503 提示重试。

## 复跑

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
| 单元测试与构建 | 前端 218 项通过，含新增 25 项。类型检查、构建和现有 OpenAPI 校验通过。 |
| 1366×768 与 390×844 | 两个视口均无横向溢出。21 条结果分两页，重复命中只计一条。字幕内 HTML 原样显示。检查首条、中间、末条和单条字幕，并验证重审后第 4 条移到第 1、2 条之间的情况。 |
| 定位与失效 | 搜索页显示 2 秒，定位响应更新为 8.125 秒，两个视口的 `seeked` 均为 8.125 秒。跨视频的 13 秒目标超出 12 秒媒体时长，原位置保留。合法目标能切到另一个视频。撤回发布后 404 清理，随后撤权 403 清理。 |
| 播放失败后重试 | 模拟合集取流返回 503，复查片单仍有该视频。恢复服务后，直接点击同一视频的字幕命中，播放器保留新视频源并暂停在 8.125 秒。 |
| 原有播放回归 | [#13 浏览器用例](../../../backend/tests/playback_browser.py)使用真实 FastAPI、隔离 PostgreSQL 17.12 与 Chrome 159，4 项通过。生成服务故障使用替身，播放请求返回 206，草稿返回 404。 |

[桌面搜索与上下文](search-1366-context.png) · [手机定位](search-390-position.png) · [手机撤权状态](search-390-revoked.png)

## 接入真服务后复验

- 与 A 核对 [V3-01 至 V3-03](https://github.com/onnisama/Course-Video-Intelligence/blob/8d0188537aaf870ded54d354cd02b68302604d92/docs/testing/测试计划.md#L203-L205)。准备跨课、草稿、重审、未确认及已发布字幕，核对计数和分页仅涵盖可见命中。检查字面量 `%`、`_`、反斜杠，并验证同起点以 `sequence_no` 确定邻接顺序。
- 与 C 核对 B-06 / V3-04。保留旧搜索页，把同一片段从 118 秒修订到 121 秒再发布，按同一 ID 跳转。暂停状态下捕获 `seeked`，逐点误差不超过 1 秒。
- 联合复验 V3-07。在搜索与展开、定位、取流之间分别撤权或回退重审，核对真实响应、命中数、旧时间点和后续 Range 请求均符合权限要求。
