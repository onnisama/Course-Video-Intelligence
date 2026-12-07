# 项目实施与协作说明

课程硬性要求以[项目实践要求](requirements/软件工程课程设计要求-版本2.pdf)和本班正式通知为准。下文的功能和交付计划用于团队筹备，具体范围由选题审核和后续需求基线确定。

## 课程要求与项目落实

### 规模与约束

| 课程要求 | 项目落实方式 |
|---|---|
| 真实业务背景、中等规模项目，选题须经教师审核 | 面向高校课程视频管理、复习与内容定位场景，使用选题 Issue 留存审核结论 |
| 至少 3 个可交付增量 | 按基础平台、AI 结构化处理、智能检索与交付分阶段实现 |
| 至少 20 个用例 | 在需求分析阶段建立用例清单，包含功能和非功能需求用例 |
| 至少 2 个非功能需求用例 | 重点考虑权限安全、异步处理响应性、外部服务故障恢复等 |
| 至少 15 个分析类 | 基于业务职责进行 CRC 分析和类建模，不以数据库表数量替代分析类 |
| 至少 3 种用户角色 | 教师、助教、学生；管理员作为平台管理角色按需纳入 |
| 权限控制 | 后端对课程、视频、字幕和审核操作执行服务端权限校验 |
| 至少 1 个外部集成点，从第三方登录、支付、地图或消息推送中任选其一 | 拟接入 ASR 和 LLM；课程合规方案待确认，详见下节 |
| 至少识别并管理 1 个技术风险 | 重点跟踪 ASR 时间戳质量、AI 输出准确性、视频处理资源和外部 API 可用性 |

### 课程交付清单

按课程进度维护交付物，提交状态以实际验收为准。每周安排见[课堂检查点](checkpoints.md)。

| 交付物 | 验收要点 |
|---|---|
| 项目章程与过程模型论证 | 在 README 中记录章程，团队结合项目特点完成过程模型的选型论证 |
| 需求调研与规约 | 开展真实干系人访谈，形成访谈纪要、SRS、需求基线和变更记录 |
| 需求建模 | 用例图、至少 3 个细化用例及活动图、CRC 卡、类图、至少 2 个关键类状态图 |
| 设计规约与正式评审记录 | 记录体系结构、部署图、数据库、接口和至少 2 个核心构件的详细设计。每份规约保留至少一次正式评审记录 |
| 代码仓库、CI 配置与评审记录 | 全周期 Git 管理，保留 PR 评审和可追溯提交 |
| 迭代开发 | 至少 2 轮计划—构造—测试—评审，并形成迭代计划与回顾 |
| 测试 | 提交单元、集成和验收测试计划与报告，声明核心模块的单元测试覆盖率。由客户视角的成员编写验收用例 |
| 交付演示 | 提供可运行的部署系统与演示脚本，现场各演示至少 1 项功能和非功能特性 |
| AI 使用报告 | 提交 2–3 页报告，记录工具、各阶段参与比例估计、人工把关及 1–2 个真实案例，附团队反思 |
| 组内贡献度互评表 | 按人统计 Git 提交并提交组内贡献度互评表（0–10 分） |

## 外部集成

项目计划集成第三方 ASR 和 LLM 服务，这是核心业务流程的一部分。

任何第三方服务的接入都必须遵守服务条款、数据授权和个人信息保护要求。

## 计划交付增量

以下是初步版本规划，具体功能和验收标准由后期确定。

| 版本 | 目标 | 主要交付内容 |
|---|---|---|
| [v0.1 - Core Platform](https://github.com/onnisama/Course-Video-Intelligence/milestone/1) | 建立最小业务闭环 | 用户登录与角色、课程管理、课程成员、视频上传和播放 |
| [v0.2 - AI Processing](https://github.com/onnisama/Course-Video-Intelligence/milestone/2) | 完成视频内容结构化 | 处理任务、音频提取、ASR 字幕、LLM 章节与摘要、人工审核 |
| [v0.3 - Intelligent Retrieval](https://github.com/onnisama/Course-Video-Intelligence/milestone/3) | 完成学习者核心场景 | 字幕检索、时间戳跳转、测试、部署与演示。学习辅助按调研结论决定是否纳入 |

将已经排入某个增量的可验收 Issue 关联到对应仓库 Milestone，看板沿用同一 `Milestone` 字段。仅在交付日期经团队确认后设置截止日期。该增量验收通过并发布对应 Release 后，由组长关闭 Milestone。

## 仓库目录约定

建议目录如下。实施以仓库现状和团队确认的架构为准，按实际需要建立目录，沿用已有模块边界。前后端、API、数据库和媒体处理的具体约定见[工程实现规范](engineering-guidelines.md)。

```text
.
├── .github/              # Issue / PR 模板、GitHub Actions
├── backend/              # 后端业务服务
├── frontend/             # Vue 前端
├── database/             # 数据库初始化、迁移和测试数据
├── docs/                 # 软件工程课程交付文档与模型
├── tests/                # 跨模块测试或端到端测试（按实际项目结构调整）
├── scripts/              # 开发、检查和部署脚本
├── .env.example          # 环境变量名称与示例，不包含真实密钥
├── .gitignore
├── AGENTS.md             # AI 编程助手的项目约束
└── README.md             # 项目说明与团队信息
```

### 文档管理约定

- `README.md` 和 `AGENTS.md` 位于仓库根目录。
- `docs/` 统一存放课程要求的项目文档、需求规约、分析模型、设计规约、测试报告和迭代回顾。
- `docs/design/` 维护[数据库 ER 图](design/database-er.md)和 [OpenAPI 契约](design/openapi.yaml)，分别与迁移和接口实现同步。
- 文档随仓库进行版本管理，修改通过分支和 PR 提交。
- 只在相应课程阶段创建和维护文档，不提前创建大量空白模板。
- 每张模型图的源文件独立入库，单独提交一个 PR，并与对应的需求和设计保持一致。

## 开发与协作规范

### Issue 驱动开发

- 任何实质性改动开始前，先确认已有 GitHub Issue 是否覆盖该任务，缺少对应 Issue 时先创建。功能、缺陷、需求变更、重构、测试、文档和配置改动均按此执行。
- Issue 正文写清为什么做（背景与目标）和要做什么（范围与验收标准）。负责人使用 `Assignees`，优先级记录在看板的 `Priority` 字段。
- 需求变更须走申请、评审、批准流程并留痕。记录变更原因、影响分析和批准结论，实施经关联 PR 合并且满足验收标准后关闭 Issue。
- 重要决策应在 Issue、PR 或版本化文档中留痕。

Issue 标题使用 `[英文类型] 中文描述` 格式。类型按以下写法保留大小写，右方括号后留一个空格。中文描述写清任务对象和目标，技术名词可保留原文。

- `[Project Proposal]` 项目选题，例如 `[Project Proposal] 提交课程视频检索平台选题方案`
- `[Feature]` 功能开发，例如 `[Feature] 支持按关键词检索课程字幕`
- `[Bug]` 缺陷修复，例如 `[Bug] 修复字幕搜索结果跳转时间偏移`
- `[Task]` 普通任务，例如 `[Task] 整理项目文档入口`
- `[Change Request]` 需求变更，例如 `[Change Request] 调整助教的章节审核权限`

### 标签

每个 Issue 选一个 `type:` 标签描述任务类型，再按主要改动选择 `area:` 标签。跨模块时可补充相关 `area:` 标签。

- `[Project Proposal]` 使用 `type: docs` 和 `area: init`。
- `[Feature]` 使用 `type: feature`，`[Bug]` 使用 `type: bug`，`[Change Request]` 使用 `type: change-request`。
- `[Task]` 按内容选 `type: task`、`type: docs`、`type: design` 或 `type: test`。
- `area:` 用于按模块分工和筛选。例如字幕检索用 `area: retrieval`，音视频提取用 `area: video-processing`，调用 ASR 或 LLM 接口用 `area: ai-integration`。

示例 `[Feature] 支持按关键词检索课程字幕` 使用 `type: feature`、`area: retrieval`，排入交付计划后关联 `v0.3 - Intelligent Retrieval`。

### Projects 看板

在 [Course Project Management](https://github.com/users/onnisama/projects/2) 跟踪正在推进或待排期的仓库 Issue，核对每项任务的负责人、标签和所属增量。

- `Status` 表示当前状态。`Backlog` 为待排期或待开始，`In Progress` 为正在处理，`In Review` 为已提交评审或验收，`Done` 为已验收或依流程结案。看板已启用关闭 Issue 的自动化，更新状态前先核对验收或结案依据。
- `Priority` 记录排期优先级。`P0` 用于阻塞当前交付或核心流程的事项，`P1` 用于当前计划内的事项，`P2` 用于可延期的改进。排期调整时同步更新该字段。
- `Milestone` 表示目标交付增量。立项、课堂调研等尚未归入版本交付的事项可留空，按[课堂检查点](checkpoints.md)跟踪。

### Git 分支与提交

- `dev` 是组内开发集成分支。业务功能、修复和配套测试从 `dev` 创建对应 Issue 的独立工作分支，经 PR 评审和 CI 检查后合回 `dev`，在本地或组内开发环境联调。
- `main` 是受保护的稳定分支，承载课程检查点和可交付版本。独立的课程材料从 `main` 创建 `docs/*` 分支，经 PR 合入 `main`。需要随代码一起评审的设计、接口和测试文档随相应业务 PR 一起提交。
- 课程材料合入 `main` 后，将 `main` 同步到 `dev`，让开发使用已评审的需求和设计。一个增量在 `dev` 验收后，以 `dev` 为来源、`main` 为目标发起交付 PR，核对分支差异均属于本次交付范围。尚在开发的任务留在各自的工作分支。

分支名建议使用英文类型和以连字符连接的小写英文短名，例如 `feature/transcript-search`。分支类型按改动内容选择。

- `feature/short-description`
- `fix/short-description`
- `docs/short-description`
- `test/short-description`
- `chore/short-description`

Commit 首行建议采用 Conventional Commits 格式 `type(scope): 中文描述`。类型和可选的模块名使用英文，中文描述写明本次提交实际完成的改动。

- `feat(video): 新增课程视频上传接口`
- `fix(auth): 修复课程资源访问校验`
- `docs(readme): 补充项目文档入口`
- `test(transcript): 补充字幕时间戳边界测试`

### 拉取、同步与推送

以下用 `origin` 表示团队仓库。切换分支或合并前先用 `git status` 确认当前分支和工作区，妥善保存未提交的改动。首次共享 `dev` 时，由仓库维护者按授权建立远程 `dev`。

**开始业务任务**。确认 Issue 后，从已同步的 `dev` 创建工作分支，PR 的目标选 `dev`。首次在本地检出 `dev` 时，先按下文的跟踪方式检出 `origin/dev`。

```bash
git switch dev
git pull --ff-only origin dev
git switch -c feature/course-members
```

**开始课程文档任务**。确认 Issue 后，从已同步的 `main` 创建文档分支，PR 的目标选 `main`。

```bash
git switch main
git pull --ff-only origin main
git switch -c docs/git-workflow
```

**接手已有远程分支**。以首次检出共享 `dev` 为例，其他远程分支替换相应分支名。本地已有该分支时，切换到它并用 `git pull --ff-only` 拉取对应上游。

```bash
git fetch origin
git switch --track origin/dev
```

**同步工作分支**。日常同步同名远程分支时用 `git pull --ff-only`。需要纳入最新的 PR 目标分支时，先确认仍在工作分支，再合并 `origin/dev`（业务工作分支）或 `origin/main`（课程文档分支）。以下以业务工作分支为例。

```bash
git fetch origin
git merge origin/dev
```

如果本地和远程工作分支已分歧，先 `git fetch origin`，用 `git log --oneline --left-right HEAD...origin/docs/git-workflow` 查看双方提交。与协作者确认后，在当前工作分支上执行 `git merge origin/docs/git-workflow`。如有冲突，解决并完成此次合并后复查改动、重跑适用检查，保留已发布的提交历史。

**同步课程进度**。课程材料合入 `main` 后，从最新的 `origin/dev` 建同步分支，把 `origin/main` 合入该分支，经 PR 合回 `dev`。有冲突时先在同步分支解决，再确认需求、设计和实现相符。

```bash
git fetch origin
git switch --no-track -c chore/sync-main-to-dev origin/dev
git merge origin/main
```

**推送工作分支**。提交并检查改动后，首次推送用 `-u` 建立上游，后续推送显式指定同一分支。因远程有新提交而被拒绝时，先在当前分支执行 `git pull --ff-only`。如果提示两端已分歧，按上面的分歧处理流程同步后再推送。

```bash
# 首次推送
git push -u origin docs/git-workflow
# 后续推送
git push origin docs/git-workflow
```

**PR 合并后更新本地**。确认工作区已妥善保存，切回 PR 的目标分支并拉取最新结果。以下以业务 PR 为例，课程文档和交付 PR 将命令中的 `dev` 替换为 `main`。

```bash
git switch dev
git pull --ff-only origin dev
```

### Pull Request

- PR 标题沿用 Issue 的 `[英文类型] 中文描述` 格式，按 PR 实际提交的改动拟定，例如 `[Feature] 实现字幕关键词检索与时间戳跳转` 或 `[Task] 完善项目仓库协作规范`。
- 每个 PR **必须关联一个主 Issue**，并在正文写明为什么做（变更目的）和做了什么（主要改动）。同时列出关联 Issue、实际运行的测试命令与结果、风险和 AI 参与情况。相关 Issue 可作为补充引用。
- 目标为 `dev` 的 PR 使用普通引用 `关联 #123`，合并后记录组内集成或验收结果。目标为 `main` 且完整解决 Issue 时使用 `Closes #123`，使 GitHub 在合并时关闭该 Issue。部分交付继续使用普通引用，按验收进度跟踪 Issue。[GitHub 的 PR 与 Issue 关联说明](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/linking-a-pull-request-to-an-issue)
- `dev` 和 `main` 的 PR 均由评审者核对 Issue、改动范围和验收证据。合并前须有至少一名非作者团队成员批准，所需检查通过，且冲突与评审讨论已解决。合入 `main` 时使用 GitHub 的 **Create a merge commit**，保留分支提交历史。[GitHub 合并方式说明](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/about-merge-methods-on-github)
- 不得通过无意义拆分提交或 PR 数量制造虚假贡献。

### 质量保障

- 每项核心功能应有明确验收标准。
- 新增或修改业务逻辑时同步增加或更新测试。
- GitHub Actions 在推送和 PR 时运行检查，合并前以 CI 通过为门禁。[CI 工作流](../.github/workflows/ci.yml)
- 测试失败时不得以跳过测试或屏蔽检查的方式绕过质量门禁。
- 启用自动部署后，`main` 的 push CI 成功触发组员联调环境 `18081` 的更新。交付版本部署后按增量计划复验，并保留 Release 和部署证据。[联调部署说明](../deploy/README.md#自动发布到组员联调环境)
- 需求、设计、实现和测试之间应保持可追溯关系。

## 安全与数据合规

1. 第三方 API Key、数据库密码、SSH 私钥等只能通过本地环境变量或受控密钥配置提供，严禁提交到 Git。
2. 前端不得直接持有第三方 ASR/LLM API Key；外部 API 调用由后端完成。
3. 仅使用自制、公开授权或已获得明确许可的课程视频和音频进行开发、测试与演示。
4. 未经授权，不得将课程视频、字幕或个人信息发送给第三方 AI 服务。
5. 后端必须校验用户对课程、视频、字幕和审核操作的访问权限，不能只依赖前端隐藏按钮。
6. 上传文件应校验类型、大小和文件名；不得信任客户端传入的文件路径。
7. 日志应避免记录密钥、完整个人信息和不必要的原始媒体内容。
