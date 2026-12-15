# v0.1 基础平台测试验收报告目录

本目录汇总 `v0.1 - Core Platform` 各成员的模块自测、覆盖率声明与交叉验收记录，对应 [Issue #64](https://github.com/onnisama/Course-Video-Intelligence/issues/64) 及测试计划 `docs/testing/v0.1-test-plan.md`（PR `#65`）。

## 成员验收记录与覆盖率索引

| 成员 | GitHub ID | 验收记录文件 | 状态 | 主责/交叉验收范围 | 覆盖率声明摘要 |
|---|---|---|---|---|---|
| A | `onnisama` | `v0.1-acceptance-a.md` | 待提交至本分支（已在 `#64` 评论） | 9 项主责 + 3 项交叉 + 2 项配合；基线 1–4 项 | 核心五模块 `445/455 ≈ 98%` |
| B | `GuguViolet89` | `v0.1-acceptance-b.md` | 待提交 | `TC-01-03/06/08/17/19` 交叉验收 + 学生端自测 | 待补充 |
| C | `SE-MAX-F` | `v0.1-acceptance-c.md` | 待提交 | `TC-01-16` 交叉验收 + 上传与播放模块自测 | 待补充 |
| D | `Lrem1112` | [v0.1-acceptance-d.md](v0.1-acceptance-d.md) | 已提交 | 基线第 5 项 + 13 项交叉验收 + 成员管理自测 | 成员后端 `141/142（99.3%）`，前端成员单测 `30 passed` |

## 协作约定

1. 基于共享分支 `docs/v0.1-acceptance-reports` 协作，推送前先执行 `git pull --rebase`。
2. 每人仅新增或修改本人对应的 `v0.1-acceptance-{a,b,c,d}.md`，并在提交个人报告后同步更新本 `README.md` 的状态与覆盖率声明摘要。
3. 四人材料齐备后由测试负责人（`@Lrem1112`）统一向 `dev` 提交合并 PR。
