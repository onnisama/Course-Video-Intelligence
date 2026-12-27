# AI 使用报告

**AI 课程视频结构化管理与智能检索平台** · 2026-12-26 · 第八课阶段评审稿 · [任务 #102](https://github.com/onnisama/Course-Video-Intelligence/issues/102)

[两页 PDF](./AI使用报告.pdf) · [逐条统计明细](./AI使用统计明细.csv) · [AI 使用规约与原记录](./AI-usage.md)

## 一、各阶段的使用情况

在有可比估计的记录中，AI 对编码和测试产出的平均贡献都接近八成。两次人工评审发现了自动化测试漏掉的问题，分别涉及退出后的课程访问和异常字幕的保存。

ChatGPT、Codex 用于调研和写作。Codex、DeepSeek（dsh、Harness）和 Antigravity（Gemini）用于设计、编程和测试。C 用豆包录音文件识别 2.0 做样片对照。

以 main 的 74 条与 dev 的 81 条真实记录为准。两边有 64 条编号和正文完全相同，保留 main 版本，另补 dev 独有的 17 条。A、B、C、D 分别有 34、22、19、16 条。 数据来源为 [main 203461d](https://github.com/onnisama/Course-Video-Intelligence/blob/203461d63d565968778d899ee449356ac7191086/docs/AI-usage.md) · [dev 136ac84](https://github.com/onnisama/Course-Video-Intelligence/blob/136ac84ce8579d144c71e3eaeb6ada59bc2eeb24/docs/AI-usage.md)。只统计 §6.4，排除模板、模拟样例和未合并的工作分支。

| 阶段 | 纳入均值 / 登记 | AI 参与估计 | 主要用途 | 人工把关方式 |
|---|---:|---:|---|---|
| 立项与选型 | 3 / 3 | 48.3% | 立项材料与识别方案比较 | 核对立项范围，试听样片 |
| 需求调研 | 4 / 4 | 52.5% | 问卷、竞品及首轮故事 | 复核问卷分母和原文 |
| 需求建模 | 14 / 14 | 56.8% | SRS、模型与需求追溯 | 逐条对照故事与验收条件 |
| 系统设计 | 16 / 16 | 79.7% | 接口、数据与构件设计 | 互查并发、版本和异常规则 |
| 编码实现 | 32 / 35 | 80.5% | 权限、播放、生成和校对 | 由其他成员复现并复审 |
| 测试 | 9 / 10 | 81.1% | 用例、契约检查与联调 | 核对浏览器行为和接口响应 |
| 部署运维 | 6 / 6 | 77.5% | 数据库、部署与回滚 | 审核访问范围与回滚步骤 |
| 文档编写 | 3 / 3 | 73.3% | 协作规则与发布说明 | 对照发布和选型结论 |

按各条记录的主要产出归入一个阶段。对同一阶段有可用百分比的记录取算术平均，保留一位小数。每条权重相同，结果只描述已登记的产出，不能推算项目总工时或个人贡献。

AI-B-006 至 AI-B-009 的约 100% 仅指初稿，保留在明细中，未计入均值。AI-B-010 原记录缺少数字，B 于 12 月 26 日补充确认为约 70%。本轮新登记的工作留待下次汇总。

按主要产出归类时，问卷形成的首轮故事归需求调研，SRS 和后续一致性修订归需求建模。以实现或修复为主的记录归编码实现，独立验收与自动校验归测试。选型对比归立项与选型，已定结论的文档同步归文档编写。

## 二、两次评审怎样改变了结果

### 01　退出登录后，为什么还能看到课程？

AI-B-010  ·  学生课程入口

**发现**　C 在本地联调时发现，学生退出登录或被撤销课程权限后，点击浏览器的后退按钮，旧账号和课程仍可能出现在列表中。

**修订**　C 在临时副本中验证了改法。B 借助 Codex 调整页面恢复逻辑，让课程列表和详情页从后退缓存恢复时都重新校验会话。

**复核**　退出后再返回，页面显示登录入口。撤权后再返回，只移除失去权限的课程。前端 46 项测试及构建通过，C 复审批准。

[原始记录](https://github.com/onnisama/Course-Video-Intelligence/blob/203461d63d565968778d899ee449356ac7191086/docs/AI-usage.md#L823-L835) · [复审后记录](https://github.com/onnisama/Course-Video-Intelligence/blob/0a521cbfa41b666505931a0066c9b0561ea113f6/docs/AI-usage.md#L829-L841) · [PR #61 的两轮评审](https://github.com/onnisama/Course-Video-Intelligence/pull/61) · [修复 3066def](https://github.com/onnisama/Course-Video-Intelligence/commit/3066defee47b1721aacb22da591d142fff12a4d4)

### 02　字幕保存失败时，数据库会被改动吗？

AI-B-022  ·  字幕保存

**发现**　D 在批准 PR #96 后补充了一个边界输入。JSON 可以表示孤立的 UTF-16 代理项，原有校验会让它进入写入流程，随后触发编码异常。

**修订**　B 借助 Codex 复现异常，在写入前检查文本能否编码为 UTF-8。回归测试同时发送非法输入和合法代理对，避免误拒正常字符。

**复核**　非法输入返回 422，响应禁止缓存，字幕、视频和修订日志均无变化。合法字符能完整写入字幕和日志。补丁通过自动化回归，合并后 CI 通过。

[原始记录](https://github.com/onnisama/Course-Video-Intelligence/blob/136ac84ce8579d144c71e3eaeb6ada59bc2eeb24/docs/AI-usage.md#L966-L978) · [D 的补充意见](https://github.com/onnisama/Course-Video-Intelligence/pull/96#issuecomment-8033906585) · [修复 549a092](https://github.com/onnisama/Course-Video-Intelligence/commit/549a092411ae6bea2946bf1f50166480111ff788) · [合并后 CI](https://github.com/onnisama/Course-Video-Intelligence/actions/runs/51596309216)

## 三、团队反思（讨论稿）

**工程师要把判断写进测试**　AI 可以快速写出常规流程，但仍可能遗漏状态变化和异常输入带来的问题。评审者把“退出后再后退”和“异常文本写入前后”变成可复现的步骤，开发者就能把修复固化成回归测试。

**下一轮怎样把关**　建议每个关键改动都保留一个失败样例、一条修复提交和一次复测结果。对权限与数据修改，除页面提示外，还要验证服务端返回值和数据库是否发生了不该发生的变化。

## 定稿前核对

AI-A-018 有验证结果，缺少独立的人工审核说明，需由 A 补充。请各成员在定稿前核对自己的参与比例、审核事实及上述反思。

报告由 B 借助 Codex 汇编。两个案例的测试数量和审查结论均对应当次提交。产品模型的选型变更另见 [#99](https://github.com/onnisama/Course-Video-Intelligence/issues/99)，本稿不作选型决定。
