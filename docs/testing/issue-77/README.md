# 视频校对工作台 · B 的 v0.2 自测

2026-12-24，基于 `dev` 的 `483fa0a`。主任务 [#77](https://github.com/onnisama/Course-Video-Intelligence/issues/77)，包括 [#15](https://github.com/onnisama/Course-Video-Intelligence/issues/15) 文本、[#16](https://github.com/onnisama/Course-Video-Intelligence/issues/16) 时间校对与 [#86 的 B1、B2](https://github.com/onnisama/Course-Video-Intelligence/issues/86#issuecomment-8023403547)。

[观看校对演示（MP4，8.4 秒）](./review-demo.mp4) · [编辑副本](./edit-1366.png) · [教师重试](./retry-1366.png)

录屏用无声合成课件。第二句定位到第 5 秒，返回第一句校对并保存，退出后重新打开，再检查章节摘要。预览和字幕保存走实际 FastAPI 路由，浏览器测试用隔离的 SQLite、合成会话、审核稿响应和生成状态。未请求外部 AI。

## 复测校对主线

在仓库根目录运行以下命令。常规 CI 无须安装浏览器依赖。可选走查需要已安装的 Chrome、FFmpeg、后端开发依赖和 Python Playwright，使用构建后的前端，不连接开发服务器或共享库。

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm test
pnpm run typecheck
pnpm run build
cd ../backend
python -m pytest tests/test_subtitle_review.py -m "not postgres"
python -m pip install playwright
python -m tests.review_browser
```

[走查脚本](../../../backend/tests/review_browser.py)以测试图复现两句字幕样例。脚本拦截测试浏览器的请求，已授权助教通过真实课程权限校验并保存一次。生产 Vue 组件只调用[接口适配层](../../../frontend/src/reviewApi.ts)。数据库并发用例随 `pytest -m postgres` 在独立 Schema 中执行，使用仓库已有的 `TEST_POSTGRES_URL` 测试配置。

## 布局与联动

| Chromium 159，CSS 像素 | 观察 |
|---|---|
| [原页面 1366×768](./before-1366.png) | 按 #77 指定的 `7d388b2` 构建，助教看到上传记录和状态 |
| [校对页 1366×768](./after-1366.png) | 原视频控件、当前时间、当前句与上下句同屏可见，焦点可见，未出现横向滚动条 |
| [1440×900](./after-1440.png) · [1280×800](./after-1280.png) | 双栏可见，时间码、状态和操作无横向溢出 |
| [390×844，整页截图](./after-390.png) | 单栏上下排列，页面宽 390 像素，纵向可查看确认栏 |

- 3600 秒视频对应 600 行字幕，按 200 条一页读取 3 页。1366×768 下连续 120 帧每帧设置滚动位置前进 600 像素，字幕行 DOM 峰值 13 个。相邻 `requestAnimationFrame` 间隔中位数约 16.6 ms，第 95 百分位约 17.3 ms。单次本机抽查，仅反映本机走查表现。
- 依次切换 15 个相邻时间点，15 次均匹配目标行。手动浏览后跳至 3001 秒，列表未抢滚动，点「回到当前句」恢复跟随。`End` 键可到达第 600 句。非编辑态空格可播放、暂停，输入框中空格正常录入。
- 切换章节和返回课程均能取消放弃修改。并发冲突后保留输入，刷新后可对照新版，选择重新编辑只提示一次。撤权后停止预览，清空受限内容。已发布视频取消暂停提示不提交，确认后才发送起止时间及暂停同意字段。
- 通过测试响应核对教师授权、生成失败、使用原视频重试、成功后自动刷新一次。助教无生成和发布入口。未确认计数非零时教师发布按钮不可用。

## 数据与依赖

- 本地 `pytest` 共 362 项通过，含 PostgreSQL 16.2 并发检查和真实媒体工具回归，另有 6 个子测试通过。两名审核人使用同一版本时仅一笔成功，另一笔返回冲突。写日志失败时字幕、确认状态、两个版本和发布状态一起回滚。学生越权保存返回 403，正文与版本不变，留下单条拒绝日志。重审期间学生列表移除视频，原播放请求返回 404。
- 在独立目录额外接入 C 的 [#95](https://github.com/onnisama/Course-Video-Intelligence/pull/95) 提交 `95e884a`。A 受理任务，C 的 12 秒样例通过真实媒体工具、本地模拟 ASR/LLM 和 PostgreSQL 生成两句字幕、一个章节。校对首句后片段版本从 1 到 2，视频内容版本从 0 到 1，保留原生成批次，写一笔修订日志，预览分段返回 206。该检查只在测试库补齐 D 的内容版本、发布时间与日志表。
- 未复制 C、D 的迁移。正式联验仍需接入 D 的 `GET V/review`、实际版本与日志表、章节修订、确认、提交及重新发布接口。接通后复测修改已发布字幕、暂停访问、重新确认、发布与学生恢复访问，补录全链路。学生检索和按新时间跳转属于 v0.3 的 #31 联验。
