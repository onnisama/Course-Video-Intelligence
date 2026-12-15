# 需求分析与建模阶段个人作业

**成员 B（[GuguViolet89](https://github.com/GuguViolet89)）** · 需求分析师、开发工程师②、AI 使用负责人

## 一、我负责的工作

我负责学生检索与观看模块。学生复习时可能只记得一个关键词，连老师在哪节课讲过都不确定。我围绕这个场景，整理了从课内搜索、查看上下文到跳转播放的需求，也考虑了学生已经打开某个视频、想直接按章节复习的情况。

- **需求分析**　参与汇总调研与竞品分析报告，整理 5 条功能需求和 1 条检索性能需求，根据评审意见修订需求规约（SRS）第 3.2.2、4.2 和 5.1 节。
- **分析建模**　绘制学生检索与观看顺序图、类图片段，整理与其他模块共用的类及其关系。
- **需求追溯**　依据全组模型，为追溯矩阵中的 21 项功能需求和 4 项非功能需求补充对应的模型元素及验证说明。

相关任务　[Issue #14](https://github.com/onnisama/Course-Video-Intelligence/issues/14) · [Issue #40](https://github.com/onnisama/Course-Video-Intelligence/issues/40) · [Issue #59](https://github.com/onnisama/Course-Video-Intelligence/issues/59)

## 二、实际遇到的问题和处理过程

### 1. 问卷里说的“全部视频”，写进需求时要加哪些限制？

问卷中，316 名学生里有 175 人选择了“搜索一门课的全部视频”。这说明学生希望跨视频查找知识点，但问卷没有回答一个问题：如果老师刚上传的视频还在审核，学生能搜到里面的字幕吗？

我让 Codex 帮忙把问卷统计、用户故事 US-D01 和候选需求 CAND-R01 对应起来，再结合课程权限和发布规则，把“全部视频”限定为学生有权访问的当前课程中已发布的视频。我在验收场景里设定，同一个词同时出现在课程 A 的已发布视频、待审核视频和课程 B 的视频里。学生搜索 A 时，只能看到第一类结果，连其他两类内容的命中数量也不能显示。

**相关记录**　[调研与竞品分析汇总稿](https://github.com/onnisama/Course-Video-Intelligence/commit/490a0decebc2e7da1f4bf1ad95f7921fffdc37de) · [Issue #28](https://github.com/onnisama/Course-Video-Intelligence/issues/28)

### 2. 搜索结果显示正确，为什么还可能跳错视频？

初稿里，结果展示主要检查视频名称和字幕文本，点击时间点则放在另一个用例里。把两个用例连起来看，假如两段视频都在第 02:15 讲了同一个关键词，即使播放器停在 02:15，也不能说明打开了正确的视频。

评审后，我把展示和跳转放进同一个多视频场景，要求每条结果的视频名称、命中字幕和可点击时间点都来自同一片段。展开上下文时也要留在这个视频里，默认取前后各一条。命中第一条字幕时只补后文，不能接上一个视频的最后一句。

Codex 根据评审意见整理了 Given／When／Then 验收条件，并协助我把这些改动同步到 SRS 的典型场景和功能需求中。

**相关记录**　[Issue #29](https://github.com/onnisama/Course-Video-Intelligence/issues/29) · [Issue #30](https://github.com/onnisama/Course-Video-Intelligence/issues/30) · [评审前后的 SRS 差异](https://github.com/onnisama/Course-Video-Intelligence/commit/00d475f44a2430c5c6bf69cb75236a6748b135c3)

### 3. 两个人验收同一次跳转，怎样才能得到可比较的读数？

如果视频跳转后继续播放，一个人立刻读时间，另一个人过两秒再读，后者就可能把正常播放的两秒也算进误差。初稿中定位误差还列在待评审项里，修改时需要同时说清楚测量时机和允许误差。

我把验收步骤写成先暂停播放，再发起跳转，等播放器触发 `seeked` 事件后立即读取 `currentTime`。从搜索结果进入时，与字幕起点比较。从当前视频的章节目录进入时，与已确认、已发布的章节起点比较。两者的绝对误差都应不超过 1.0 秒。Codex 帮我逐项比对两条用户故事，统一了测量步骤，保留了目标时间的区别。

**相关记录**　[Issue #31](https://github.com/onnisama/Course-Video-Intelligence/issues/31) · [Issue #32](https://github.com/onnisama/Course-Video-Intelligence/issues/32) · [定位验收条件修订](https://github.com/onnisama/Course-Video-Intelligence/commit/00d475f44a2430c5c6bf69cb75236a6748b135c3)

### 4. 检索请求超时了，还算不算一次请求？

初稿中并发数、超时阈值和失败率分母都待确认。如果只统计成功返回的请求，最慢的请求一旦超时，反而会从结果里消失。

我让 Codex 按评审意见整理测试负载、计时方法和错误分类，在 SRS 中明确每轮都要看响应时间和错误率。检索接口的 P95 应不超过 500 毫秒，超过 3000 毫秒的请求算超时失败，错误率以该轮发起的全部请求为分母，上限是 1%。例如一轮发出 100 次请求，2 次超时，即使其余 98 次都很快，这一轮也不能通过。

**相关记录**　[Issue #33](https://github.com/onnisama/Course-Video-Intelligence/issues/33) · [SRS 第 5.1 节修订](https://github.com/onnisama/Course-Video-Intelligence/commit/00d475f44a2430c5c6bf69cb75236a6748b135c3)

### 5. 学生停留在搜索页时，视频被撤回或字幕被修改怎么办？

画顺序图时，搜索和点击之间的时间间隔很容易被忽略。学生可能上午搜到一段字幕，下午才点开。这时视频可能已经撤回发布，或者老师已经校正了字幕起点。

我把“搜索命中”画成临时结果。点击时，页面提交课程编号和片段编号，系统核对片段归属、课程权限与视频发布状态。视频已撤回就拒绝播放，仍可访问才读取最新起点。这样，即使页面上还显示着旧时间，也能按校对后的字幕定位。

Codex 依据 SRS 和其他组员的类图起草了 PlantUML。看过预览后，我提出放大中文、改用黑白线框。重绘时减少了嵌套和依赖线，保留了失去权限、撤回发布和时间点无效等分支。

**相关记录**　[顺序图、类图片段与交接说明](https://github.com/onnisama/Course-Video-Intelligence/commit/93f9a9e1e63f86a62d35a7213a695ab7ccb269a4) · [顺序图预览](https://github.com/onnisama/Course-Video-Intelligence/blob/93f9a9e1e63f86a62d35a7213a695ab7ccb269a4/models/学生检索与观看-顺序图.png)

### 6. 顺序图里没有画章节跳转，怎么说明这条需求有对应的模型？

我的顺序图主要画学生从关键词搜索进入视频的过程。整理追溯矩阵时，如果把五个用例都指向这张图，读者就找不到第五个用例“按章节跳转”发生在哪里。学生可以直接从当前视频打开章节目录，整个过程都不用搜索。

我让 Codex 对照全组类图、顺序图和状态图，为每条需求列出能在图上找到的类、操作或分支。以 `UC-SRC-05` 为例，矩阵中列出了“检索与观看控制”的“读取当前视频章节”和“请求章节起点跳转”，再对应到“视频播放器”的“定位到时间点”。这样，读者就能在类图上找到章节跳转涉及的三个操作。

**相关记录**　[补充分析模型元素追溯](https://github.com/onnisama/Course-Video-Intelligence/commit/0d4d99c06d3d06385893c4e6640281386182279f) · [需求追溯矩阵](https://github.com/onnisama/Course-Video-Intelligence/blob/0d4d99c06d3d06385893c4e6640281386182279f/docs/srs/需求追溯矩阵.md)

## 三、AI 使用与个人体会

本阶段我主要使用 Codex 整理调研材料、起草验收场景、生成 PlantUML 和比对需求编号。本次总结也由 Codex 根据项目记录协助整理。具体过程见 [AI 使用记录（AI-B-001 至 AI-B-005）](https://github.com/onnisama/Course-Video-Intelligence/blob/0d4d99c06d3d06385893c4e6640281386182279f/docs/AI-usage.md)。

这次我觉得最有用的检查方法，是拿一个具体例子从用户故事一直走到图上。比如两个视频都在 02:15 命中，单看“时间点正确”很容易通过，接着问一句“打开的是哪一个视频”，就能发现还要核对片段归属。反过来，类图上能找到“定位到时间点”这个操作，也只能说明模型里安排了这项职责。定位误差和检索速度还需要实际测试，本阶段没有做播放器实测或性能压测。
