# v0.2 内容结构化、审核与发布测试验收报告目录

本目录汇总 `v0.2 - AI Processing`（冻结基线 `origin/dev@7d47e34`，Alembic `0010 (head)`）各成员的模块自测、覆盖率声明、交叉验收记录与真后端 UI 取证材料。

## 成员验收记录与覆盖率索引

| 成员 | GitHub ID | 验收记录文件 | 状态 | 交叉验收与专项复验范围 | 覆盖率声明摘要 |
|---|---|---|---|---|---|
| A | `onnisama` | [v0.2-acceptance-a.md](v0.2-acceptance-a.md) | 已提交 | `B-04`、`C-01`、`C-02`、`C-04`、`C-05`、`C-06`、`C-08`、`D-02`、`D-05`、`X-05`、`ADV-02`、`ADV-04`、`#104` PG 复验、`#75` 对接 `0010` 复验及共享环境同步/迁移（共享环境迁移与真实 AI 外发未执行） | A 主责 v0.2 三模块语句覆盖 421/451（93.35%）；含 v0.1 五模块共 8 模块 885/926（95.57%） |
| B | `GuguViolet89` | [v0.2-acceptance-b.md](v0.2-acceptance-b.md) | 已提交 | `A-01`、`A-05`、`A-07`、`C-05`、`C-07`、`D-01`、`D-03`、`D-04`、`D-05`、`T-V2-PREVIEW`、`X-01`、`#13` 播放隔离复跑及 `#77` 真后端长列表截图/录屏 | 11 项交叉验收在 v0.2 本地范围内通过。字幕后端语句 156/169（92.31%）、分支 42/50（84.00%）。前端 `review.ts`、`reviewApi.ts` 行覆盖 99.12%、分支 91.45%。[#113 合并后交叉复验](v0.2-acceptance-b.md#7-授权与界面复验)在 `dev@95eeef9` 桌面与窄屏各通过 4/4，另补 #73–#77 界面结果 |
| C | `SE-MAX-F` | [v0.2-acceptance-c.md](v0.2-acceptance-c.md) | 已提交，ADV-01 交叉复验通过 | `A-02`、`A-04`、`B-03`、`B-05`、`D-01`、`D-03` 的交叉验收及 `#100`、`#104` 的 PostgreSQL 复验通过。C-01 至 C-08 和审核预览已通过交叉验收。[ADV-01](v0.2-acceptance-c.md#42-adv-01-授权提示复验) 从 28/32 提升至 32/32。[B 在合并版 `95eeef9` 上复验](v0.2-acceptance-b.md#71-adv-01-教师授权)，桌面与窄屏各 4/4，[#113](https://github.com/onnisama/Course-Video-Intelligence/issues/113) 已关闭。T-V2-UI 已通过。[#112](https://github.com/onnisama/Course-Video-Intelligence/issues/112) 排入 v0.3（P2）。[部署后仍需验证](v0.2-acceptance-c.md#六结论与尚未完成的验收)共享环境配置、真实 AI 外发、百炼长静音、真人长视频的传输与解码、多批次处理及 `1 GiB` 候选上传上限。 | 冻结版 `7d47e34` 全量测试中，视频后端 10 个文件行覆盖率 96.24%（1151/1196），分支覆盖率 88.52%（239/270）。教师页相关 4 个 TypeScript 文件行覆盖率 97.52%（551/565），分支覆盖率 93.06%（335/360） |
| D | `Lrem1112` | `v0.2-acceptance-d.md` | 已提交 | `A-03`、`A-06`、`A-08`、`B-01`、`B-02`、`B-05`、`C-03`、`C-08`、`T-V2-PREVIEW`、`X-02`、`X-03`、`X-04`、`X-06`、`ADV-05`、`#100` PG 复验、`#13` 播放隔离复跑、`#75` 对接 `0010` 复验 | 后端审核自测 70 项 + 真实 PG 14 项；D 负责的交叉验收 17 项与 `#75`/`#77` 真后端取证全部通过（独立 HTTP 90/90、`#75` 界面 14/14、`B-05`/`#77` 界面 21/21、`X-04` DB 不可读补测 4/4）；未统计逐行覆盖率百分比 |

> 涉及 `ADV-01`、`ADV-03`（①②组）、`ADV-06`（v0.2 子项）、`T-V2-UI` 与 `v0.1` 转入回归（`#78`–`#81`、真实长视频与 `1 GiB` 上传复验），由非模块作者在各自验收记录中注明核验结论与证据。

## 隔离测试数据准备

统一使用 `backend/tests/seed_v02_acceptance.py` 在本地隔离库生成合成数据与样片（内置拦截 `127.0.0.1:28081` 与 `127.0.0.1:18081` 共享端口，非回环数据库主机须显式传入 `--allow-non-loopback`）：

```powershell
# 在 backend/ 目录下执行，口令通过环境变量传入，不写入仓库
$env:SEED_TEST_PASSWORD = "<本地隔离测试口令>"
python -m tests.seed_v02_acceptance `
  --database-url "postgresql+psycopg://<user>:<pass>@127.0.0.1:<port>/<db>" `
  --media-dir "..\data\local\v02-acceptance-media" `
  --manifest "..\data\local\v02-acceptance-media\manifest.json"
```

该脚本复用 `tests/generation_sample.py`（12 秒 `M-02` 与无音轨 `M-01`）并调用 `ffmpeg` 生成 3600 秒低码率静音 MP4（`M-03`），初始化两门合成课程、7 类测试账号（`teacher_a`、`teacher_b`、`ta_a`、`student_a`、`student_b`、`no_create_user`、`inactive_user`）、多态 `M-02` 视频（含历史空 `recipients` 授权样本）及 210 条多分页字幕（含参考字幕 `S`：`118.0–120.0s`）与 3 个章节（含参考章节 `C2`：`300.0–960.0s`）的 `M-03` 待审核/已发布样本。

- 生成的 `.mp4` 与 `manifest.json` 存放在被 `.gitignore` 忽略的 `data/local/` 或自定义临时目录，**禁止提交二进制样片**。
- `M-03` 为静音合成视频，仅用于长列表审核、重审隔离、跳转与发布回归，**不替代** `#110` 第六组中需获准后手动执行的真实外发、真实百炼长静音心跳与真人有声长视频抽查。
- 若使用 `tests/playback_browser.py`（`#13`）或 `tests/review_browser.py`（`#77`），请分别按其脚本说明运行；注意 `review_browser.py` 读稿侧仍使用 Mock，需另行连接真实后端补充 `#77` 的 `M-03` 截图/录屏。

## 协作约定

1. 基于共享分支 `docs/v0.2-acceptance-reports` 协作，推送前先执行 `git pull --rebase`。
2. 每人仅新增或修改本人对应的 `v0.2-acceptance-{a,b,c,d}.md`，并在提交个人报告后同步更新本 `README.md` 的状态与覆盖率声明摘要。
3. 发现 P0/P1/P2 缺陷时单独新建 `[Bug]` Issue（挂 `v0.2 - AI Processing` Milestone、`type: bug` 与 `area:` 标签）并在 `#110` 评论引用。
4. 真实环境与 AI 外发核对结果只记录脱敏汇总指标（耗时、音频秒数、批次数、请求数、Token 用量、定位偏差），不得提交凭据、原始日志或未授权课程素材。
5. [PR #111](https://github.com/onnisama/Course-Video-Intelligence/pull/111) 汇总四人的本地验收报告，评审通过后合入 `dev`。[#110](https://github.com/onnisama/Course-Video-Intelligence/issues/110) 保持开启。`main` 部署到共享环境后，另开 PR 补充真实环境复验结果，再按 #110 的放行标准发布 v0.2。
