# 视频校对工作台 · B 的 v0.2 自测

2026-12-24，按 [#96 评审](https://github.com/onnisama/Course-Video-Intelligence/pull/96#pullrequestreview-6494014676)复测。分支已同步 `dev` 的 `3d3db80`。主任务 [#77](https://github.com/onnisama/Course-Video-Intelligence/issues/77)，涵盖 [#15](https://github.com/onnisama/Course-Video-Intelligence/issues/15) 字幕文本、[#16](https://github.com/onnisama/Course-Video-Intelligence/issues/16) 时间校对及 [#86 的 B1、B2](https://github.com/onnisama/Course-Video-Intelligence/issues/86#issuecomment-8023403547)。

[观看校对演示（MP4，9.6 秒）](./review-demo.mp4) · [编辑副本](./edit-1366.png) · [保存结果和审核记录](./saved-1366.png) · [教师重试](./retry-1366.png)

录屏使用无声合成课件。点击第二句时间码定位到第 5 秒，按空格播放、暂停，返回第一句校对并保存，重进审核页后查看章节。预览和字幕保存走实际 FastAPI 路由。浏览器使用隔离的 SQLite、合成会话、审核稿响应和生成状态，未请求外部 AI。

## 复现校对主线

在仓库根目录运行以下命令。可选的浏览器走查需要 Chrome、FFmpeg、后端开发依赖和 Python Playwright。常规 CI 无须安装浏览器依赖。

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

[走查脚本](../../../backend/tests/review_browser.py)拦截测试浏览器的请求，使用构建后的前端、长标题和两句合成字幕。脚本检查定位、空格播放、草稿重读与重听、保存、审核记录、重新进入、窄屏标题及键盘焦点。生产组件只调用[接口适配层](../../../frontend/src/reviewApi.ts)。[前端测试](../../../frontend/test/review.test.mjs)覆盖冲突解除、重读失败、输入判断、异常计数和权限恢复等分支。数据库并发测试通过 `pytest -m postgres` 在独立 Schema 中执行，使用仓库的 `TEST_POSTGRES_URL` 测试配置。

## 评审问题复测

| 操作 | 结果 |
|---|---|
| 两人编辑同一句，后提交者遇到冲突 | 刷新保留旧输入并展示新版本。取消或切换标签页后可继续操作。写入结果尚未核实时，关闭编辑器或重读失败均不能绕过重读 |
| 同版本刷新，定位其他句，再点「重听原声」和「正在编辑」 | 回到原句，保留输入。仅多打首尾空格或把 5 改为 05 不提示未保存 |
| 点击时间码并按空格，在时间轴按方向键、Home 或 End | 自动跟随保持开启，空格控制播放。手动导航接管滚动，可见行不整行跳动。编辑框内空格正常输入 |
| 请求来源校验失败、预览报错后读稿 503、实际撤权 | 前两种保留草稿和编辑能力。实际撤权时停止预览，先核对身份和课程，再读一次列表。重新打开视频无旧提示 |
| 教师更新授权遇 422、撤销遇 503、生成前发现失效、重试遇 409 | 失败后保留仍有效的授权。失效时两处状态同步，重新授权后可操作。自动核对进度后保留拒绝原因。重试成功显示绿色状态，刷新列表一次 |
| 保存、查看版本与确认状态 | 保存中禁用返回和退出。保存后区分「本句第 2 版」与「内容版本 1」，审核记录更新到 1 条。AI 来源、人工修订及确认状态分别显示 |
| 修订已发布视频、发布返回未确认错误 | 取消暂停时不发请求，确认才带暂停同意字段。有效的未确认数分字幕与章节显示，字段异常时使用通用提示 |

### [第二轮后端复核](https://github.com/onnisama/Course-Video-Intelligence/pull/96#issuecomment-8030566098)

[字幕校对测试](../../../backend/tests/test_subtitle_review.py)共 35 项通过，含使用独立 PostgreSQL Schema 的并发用例。

- 对 3600 秒视频提交结束时间 3601 秒。即使未同意暂停访问或版本过期，仍先返回 `422 INVALID_REQUEST` 和实际时长 3600，字幕、视频和日志均未改变。学生越权和目标不存在仍分别返回 403 和 404，不透露时长。版本过期且正文未变化时仍返回 409。
- 起止时间成对提交，只有终点改变时，日志仅记录终点和版本的前后值。若本次同时把已确认字幕重置为待审核，前后值还会包含确认状态。另核对了只改起点、只改文本、文本与时间一起改、连续校对和并发写入。成功响应与冲突提示仍可读取完整字幕。
- [字幕编码补测](https://github.com/onnisama/Course-Video-Intelligence/pull/96#issuecomment-8033906585)使用 JSON 转义分别提交孤立高、低代理项。两种请求都返回 `422 INVALID_REQUEST` 和 `Cache-Control: no-store`，字幕、视频和修订记录均未变化。包含合法代理对的字幕正常保存，响应、字幕和修订日志中的文本一致。

## 布局与联动

| Chrome 159，CSS 像素 | 观察 |
|---|---|
| [原页面 1366×768](./before-1366.png) | 按 #77 指定的 `7d388b2` 构建，助教可见上传记录和状态 |
| [校对页 1366×768](./after-1366.png) · [保存后](./saved-1366.png) | 原视频控件、当前时间、当前句和上下句同屏。保存成功横幅出现后审核记录入口仍可见 |
| [1440×900](./after-1440.png) · [1280×800](./after-1280.png) | 双栏可见，时间码、状态和操作没有横向溢出 |
| [961×560 长标题和章节编辑](./editor-961.png) | 标题可展开，收起时章节标题、摘要、起止时间均可见。将文本框拉高至 570 像素，编辑器内部可滚到底部 |
| [768×768 键盘焦点](./keyboard-768.png) | 按 End 到第 600 句，时间码焦点完整可见，按上箭头回到上一句 |
| [390×844 首屏](./viewport-390.png) · [整页](./after-390.png) | 顶栏单行，视频起点距页面顶端 50 像素。第 21 句高亮范围约 618 至 742 像素，首屏完整可见 |

3600 秒视频对应 600 行字幕，按 200 条一页读取 3 页。1366×768 下连续 120 帧每帧将滚动位置前移 600 像素，字幕行 DOM 峰值 13 个。相邻 `requestAnimationFrame` 间隔中位数约 16.7 ms，第 95 百分位约 17.3 ms，仅反映该次本机抽查。依次定位 15 个时间点，15 次均匹配目标行。手动浏览后跳至 3001 秒，列表保持原位置，点「回到当前句」恢复跟随。

## 测试结果与联验范围

- 本次前端 132 项通过，类型检查和构建通过。后端 487 项及 6 个子测试通过，含 PostgreSQL 16.2 并发检查和真实媒体工具回归。OpenAPI 通过。两人按同一版本提交仅一笔成功，日志写入失败时字幕、确认状态、两级版本及发布状态一并回滚。学生越权保存返回 403，留下单条拒绝日志。重审时学生列表移除该视频，原播放请求返回 404。
- 本分支已包含 C 的 [#95](https://github.com/onnisama/Course-Video-Intelligence/pull/95)，复用 0008 生成结果表。此前与 `95e884a` 的隔离联验使用真实媒体工具、本地模拟 ASR/LLM 和 PostgreSQL，生成两句字幕和一个章节。首句校对后片段版本由 1 到 2，内容版本由 0 到 1，原生成批次不变，写入一笔修订记录，预览分段返回 206。该次只在测试库补齐 D 的版本、发布时间和日志表。
- 正式联验还需 D 的审核稿读取、内容版本及修订日志、章节修订、确认、提交与发布接口。接通后复测已发布视频修订、暂停访问、重新确认、发布与学生访问恢复，补录全流程。学生检索和按新时间跳转随 v0.3 的 [#31](https://github.com/onnisama/Course-Video-Intelligence/issues/31) 联验。
