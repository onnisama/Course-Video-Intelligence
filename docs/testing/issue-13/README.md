# 生成服务故障期间的学生播放验收

2026-12-26，成员 C 在 `dev` 的 [bfc3cbd](https://github.com/onnisama/Course-Video-Intelligence/commit/bfc3cbd52a981e7458529f2eaf19c02315607646) 上完成 [#13](https://github.com/onnisama/Course-Video-Intelligence/issues/13) 本地自测。四种故障下，学生均能打开同课的已发布视频，拖动进度条后继续观看。草稿始终不可见。对应 [SRS §5.3](../../srs/SRS.md#53-可用性) 和[测试计划 C-07、X-06、ADV-02](https://github.com/onnisama/Course-Video-Intelligence/blob/8d01885/docs/testing/测试计划.md#L150)。跨成员复验另行记录。

## 浏览器实测

同一课程放入两段不同的 12 秒合成 MP4。教师对草稿发起生成，首次失败入库后使用原视频重试。重试进入指定的模拟服务后，保持请求未完成。获授权学生在 Chrome 中登录，从「我的课程」进入课程，点击唯一的已发布视频，再用鼠标拖动原生进度条。学生检查结束后，模拟服务再次报错，测试核对重试任务失败且视频保持草稿。

| 模拟故障 | 拖动前播放时间（秒） | 拖动后播放时间（秒） | 已发布视频分段请求 | 草稿直连 |
|---|---:|---:|---:|---:|
| ASR 断流 | 0.174 → 1.187 | 7.888 → 8.897 | 206 | 404 |
| ASR 限流（429） | 0.196 → 1.203 | 7.896 → 8.907 | 206 | 404 |
| ASR 超时 | 0.136 → 1.146 | 7.895 → 8.901 | 206 | 404 |
| LLM 不可用（503） | 0.174 → 1.182 | 7.888 → 8.895 | 206 | 404 |

[ASR 超时 · 拖动前](./playing.png) · [拖动后](./after-seek.png)

时间取自播放器的 `currentTime`。四次拖动均触发 `seeked`，拖动前后分别观察到至少 1 秒的连续播放。使用本地构建的 Vue 页面、FastAPI 路由、独立 PostgreSQL 测试库和真实 FFmpeg 抽音。ASR 与 LLM 由测试替身提供，未调用外部服务。浏览器为 Chrome 159.0.8154.113，视口 1366 × 768。

## 接口回归

- **C-07 / X-06**　在重试处理中和失败落库后，使用同一学生会话分别查询列表并读取媒体。列表仅含已发布视频，完整请求返回 `200`，请求 `bytes=1024-2047` 返回 `206`，响应范围和字节均与源文件一致。直接请求草稿返回 `404 VIDEO_NOT_FOUND`。SQLite 和 PostgreSQL 各通过 4 项。
- **ADV-02**　在 ASR 超时和 LLM 不可用期间，教师分别发布另一份已经全部确认的待审核内容。两次均返回 `200`，视频转为 `published`，生成服务调用次数未增加。PostgreSQL 通过 2 项。

## 复现

准备 Python 3.13、后端开发依赖、FFmpeg、FFprobe 及独立测试库。PostgreSQL 用例沿用 [postgres_engine](../../../backend/tests/conftest.py) 夹具，通过 `TEST_POSTGRES_URL` 指向专用 PostgreSQL 17 测试实例，每例创建独立 Schema。请确认测试汇总中没有因缺少工具或数据库而跳过的用例。

在 `backend/` 下执行[接口回归](../../../backend/tests/test_generation_playback.py)。

```sh
python -m pytest -q -rs tests/test_generation_playback.py
```

[浏览器验收](../../../backend/tests/playback_browser.py)需本机安装桌面 Chrome 和 Python Playwright，在仓库根目录执行以下命令。可选环境变量 `CVI_PLAYBACK_EVIDENCE` 指定截图与每个场景的 `result.json` 输出目录。脚本仅在回环地址临时启动服务。

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm run build
cd ../backend
python -m pytest -q -rs -s tests/playback_browser.py
```
