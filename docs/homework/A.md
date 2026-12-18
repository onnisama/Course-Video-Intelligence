# A-Homework

## 这里记录需求分析与建模阶段时本人遇到的问题、如何解决以及如何使用 AI 的。

### 问题一：我在整理调研报告时，在修改组员的用户故事之后，追溯表里有些编号还是原来的，但编号指的内容已经变了，很杂乱很难整理。

解决方式：我先让 Codex 帮忙整理表格和编号，确保追溯表的内容中用户故事和候选需求对应的上，再人工核实是否正确对应并按报告里的故事正文和统计逐条核对。例如 US-D01 的课内字幕搜索，对应 CAND-R01，往回能找到问卷里选择搜索一门课全部视频的 175 名学生。Codex 整理完后，我按故事正文和问卷统计逐条核对，手动改了有问题的对应关系和措辞。

相关文件、issue 或 PR：
- [PR #5](https://github.com/onnisama/Course-Video-Intelligence/pull/5)

### 问题二：调研报告提 PR 后，组员指出 AI 使用记录的格式不合规范。作为组长，我需要规范一下 AI 使用记录的提交格式，以确保最后需要提交的 AI 使用报告足够规范。

解决方式：我协助 B 帮他修改 AI-B-001 中不规范的地方，并通过个人确定提交范式以及个人的 AI 记录例子来帮助组员规范 AI 提交方式，在 PR 里回复评审意见并请组员复核。其中，我与 Codex 沟通并定性了最终格式，要求组员都要遵守，做过的改写都写进自己的那条记录。

相关文件、issue 或 PR：
- [PR #5](https://github.com/onnisama/Course-Video-Intelligence/pull/5)

### 问题三：准备交个人用户故事时，我一开始按 SRS 目录想，差点把登录、创建课程也算进我这次要交的四条里。

解决方式：我重新看了四人分工，最后我应当提交的是成员管理、学生进入获授权课程、教师确认外部 AI 处理授权、课程资源防越权这四条，并不包括这些内容。我让 Codex 按分工和组员已有的 Issue 格式起草，发出后再逐条回看正文、标签和负责人来核对。

相关文件、issue 或 PR：
- [issue #24](https://github.com/onnisama/Course-Video-Intelligence/issues/24)
- [issue #25](https://github.com/onnisama/Course-Video-Intelligence/issues/25)
- [issue #26](https://github.com/onnisama/Course-Video-Intelligence/issues/26)
- [issue #27](https://github.com/onnisama/Course-Video-Intelligence/issues/27)

### 问题四：梳理角色权限时会出现很多问题搞不清楚，例如写角色权限表时，只写教师能管理课程太宽了。读的人可能会理解成，只要是教师就能管平台上的所有课程。

解决方式：通过和 ChatGPT 聊天来假设各种情景来细化梳理角色权限如何分配，才能保证最后形成的系统更加缜密，然后把条件写到具体课程和操作上。比如管理成员时，要看这个教师对当前课程有没有成员管理权限。Codex 帮我梳理角色表和授权流程，我再对着分工和场景检查每个角色能做什么。

相关文件、issue 或 PR：
- [SRS 提交](https://github.com/onnisama/Course-Video-Intelligence/commit/a650cc4#diff-d8ea31a71836c2410f400358d479acfc4cb2bfda0b35ebdb043bd371242a407b)

### 问题五：有些异常情况没有考虑到。例如。学生能进入获授权课程这句话只写了正常情况。学生有两门课但只获准进一门、或者一门都进不了时，列表怎么显示还不清楚。

解决方式：我通过与 AI 对话来假设各种异常情况以及后果，以此来规避由此产生的各种问题。此例中，我用 Codex 帮忙把账号条件、操作和页面结果拆开写。我也核对了依据，问卷支持的是课内学习场景，课程列表是我们据此定的入口。我在故事里放了课程 A 和 B。只授权 A 时，列表只显示 A。没有任何授权时，页面显示没有可访问的课程。	

相关文件、issue 或 PR：
- [issue #25](https://github.com/onnisama/Course-Video-Intelligence/issues/25)

### 问题六：在完善具体流程时，有些不写清楚感觉会出现歧义，从而在工程中遇到麻烦。例如。我原本把视频上传和交给外部 AI 处理在流程里连着写，读起来像是上传完就可以把材料发出去。

解决方式：我用 Codex 详细检查撰写过程中一些没有细化的地方，让它反复挑刺，我觉得有道理的就改正。例如在此处我就加了单独的授权确认。确认跟着原视频走，每次外发都要看发给谁、用来做什么、允许发哪些数据。给 ASR 的是获准的音频，给 LLM 的是获准的字幕和必要参数。

相关文件、issue 或 PR：
- [issue #26](https://github.com/onnisama/Course-Video-Intelligence/issues/26)

### 问题七：画类图时，梳理具体的类遇到一些问题。例如，如果把学生、助教直接当成用户身上的固定角色，同一个人在两门课里有不同身份就很难画清楚。

解决方式：我让 Codex 先起草 PlantUML，再对着 #24 检查关系两端的数量和课程权限说明，然后模拟一下应该怎么解决。我用 CourseMember 把课程和用户连起来，把课程角色和权限放在这条成员关系上。撤销哪门课的权限，就看对应哪条关系。	

相关文件、issue 或 PR：
- [类图提交](https://github.com/onnisama/Course-Video-Intelligence/pull/41/changes/619d9fb54d89a6e1e6d6142013d5b25e39b85008)

### 问题八：我不会 PlantUML 的画图代码具体怎么写。

解决方式：我让 Codex 起草 PlantUML源码，编译成图片后我来核对存在哪些问题，简单的问题我描述让它修改，复杂一些的 AI 怎么改都改不到我意思的我会通过 ChatGPT 来具体学习代码的写法来尝试自己修改。

相关文件、issue 或 PR：
- [类图提交](https://github.com/onnisama/Course-Video-Intelligence/pull/41/changes/619d9fb54d89a6e1e6d6142013d5b25e39b85008)

### 问题九：我们几个人分开画图，但课程、课程成员、用户和视频在多个模块里都会出现，就会出现一些冲突：

解决方式：我在画图的时候对照 C、D 的类图片段，沿用了 Course、CourseMember、User 和 Video 四个别名，再把我的片段交给全组汇总。我让 Codex 帮我比对几份 PlantUML 里的别名，我自己重点看涉及课程权限的关系。

相关文件、issue 或 PR：
- [PR #41](https://github.com/onnisama/Course-Video-Intelligence/pull/41)

### 问题十：图导出 PNG 以后，我还得弄清楚老师或组员拿着 SRS 来问时，某个用例在我这张图上该指哪里。

解决方式：我给六个课程与权限用例以及课程隔离需求标了对应元素。我用 Codex 帮忙对照用例编号和图上的类、操作，再用 PlantUML 检查语法、导出 PNG，查看类名、连线和多重性。

相关文件、issue 或 PR：
- [PR #41](https://github.com/onnisama/Course-Video-Intelligence/pull/41)