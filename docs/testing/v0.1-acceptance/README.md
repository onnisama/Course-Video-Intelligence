# v0.1 基础平台测试验收报告目录

本目录汇总 `v0.1 - Core Platform` 各成员的模块自测、覆盖率声明与交叉验收记录。[验收任务 #64](https://github.com/onnisama/Course-Video-Intelligence/issues/64) · [测试计划 PR #65](https://github.com/onnisama/Course-Video-Intelligence/pull/65) · [汇总 PR #66](https://github.com/onnisama/Course-Video-Intelligence/pull/66)

## 成员验收记录与覆盖率索引

| 成员 | GitHub ID | 验收记录文件 | 状态 | 主责/交叉验收范围 | 覆盖率声明摘要 |
|---|---|---|---|---|---|
| A | `onnisama` | [v0.1-acceptance-a.md](v0.1-acceptance-a.md) | 已提交 | 基线第 1–4 项、9 项主责、3 项交叉验收、2 项配合验证 | 五个后端核心模块语句覆盖率 445/455（约 98%） |
| B | `GuguViolet89` | [v0.1-acceptance-b.md](v0.1-acceptance-b.md) | 已提交 | `TC-01-03/06/08/17/19` 交叉验收及 `TC-01-14/15/16` 学生端自测均通过 | 学生端接口 6 项通过，前端全量 46 项通过。共享 `src/api.ts` 行覆盖率分别为 54.77% 和 68.62% |
| C | `SE-MAX-F` | [v0.1-acceptance-c.md](v0.1-acceptance-c.md) | 已提交（TC-01-10 末包场景已由 D 在 `dev@dd76099` 交叉复验通过） | [TC-01-16 交叉验收通过](https://github.com/onnisama/Course-Video-Intelligence/issues/64#issuecomment-7773541109)，上传与播放模块已自测。[#68](https://github.com/onnisama/Course-Video-Intelligence/pull/68) 已合入 `dev`，合并后两条末包回归测试及 D 独立容器复验均通过 | 视频后端语句覆盖率首轮 352/370（95.14%），修复分支 362/381（95.01%）。首轮前端相关测试 14 项通过 |
| D | `Lrem1112` | [v0.1-acceptance-d.md](v0.1-acceptance-d.md) | 已提交 | 基线第 5 项 + 13 项交叉验收 + 成员管理自测 + `#67`/`TC-01-10` 末包场景交叉复验 | 成员后端 `141/142（99.3%）`，前端成员单测 `30 passed` |

## 协作约定

1. 基于共享分支 `docs/v0.1-acceptance-reports` 协作，推送前先执行 `git pull --rebase`。
2. 每人仅新增或修改本人对应的 `v0.1-acceptance-{a,b,c,d}.md`，并在提交个人报告后同步更新本 `README.md` 的状态与覆盖率声明摘要。
3. 四人材料齐备后，由测试负责人（`@Lrem1112`）将现有 PR #66 转为正式评审，通过后合入 `dev`。
