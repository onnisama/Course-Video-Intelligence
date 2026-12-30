# 课程角色与权限

本文件说明课程级角色、操作权限和统一校验入口，对应 `FR-CRS-02`、`FR-CRS-04`、`FR-CRS-05` 和 `NFR-CRS-01`。统一入口见 [#49](https://github.com/onnisama/Course-Video-Intelligence/issues/49)，操作标识和错误响应约定见 [#9](https://github.com/onnisama/Course-Video-Intelligence/issues/9)、[#24](https://github.com/onnisama/Course-Video-Intelligence/issues/24) 和 [#63 审核预览权限](https://github.com/onnisama/Course-Video-Intelligence/issues/63#issuecomment-7722462346)。

## 角色

角色是**课程内**的成员关系，不是账号的全局属性。同一账号可以在课程 A 是助教、在课程 B 是学生、在课程 C 没有权限，服务端按目标课程分别判定。

| 角色 | 含义 |
|---|---|
| `teacher` | 课程教师。创建课程时写入，可管理成员、上传视频、审核发布。 |
| `ta` | 助教。可查看本课已上传视频，校对字幕与章节并提交审核。 |
| `student` | 学生。可访问获授权课程，播放和检索已发布内容，并对可见内容提交错误反馈。 |

## 操作与允许角色

| 操作标识 | 允许的角色 | 使用位置 |
|---|---|---|
| `course:edit` | `teacher` | #48 编辑课程信息 |
| `course:manage_members` | `teacher` | #24 课程成员管理 |
| `video:upload` | `teacher` | #9 上传课程视频 |
| `video:view_uploaded` | `teacher`、`ta` | #9 已上传列表、#10 助教核对 |
| `video:preview` | `teacher`、`ta` | #87 审核预览本课待审核、已发布视频 |
| `video:process` | `teacher` | #26 确认、查询、续签和撤销本课视频的外发授权。后续生成和重试复用此权限 |
| `content:review` | `teacher`、`ta` | #15–#18 审核读稿、校对字幕、修订章节与摘要、批量确认及提交审核；#19 查看反馈列表并标记已处理 |
| `content:publish` | `teacher` | #18 审核确认无误后发布或重新发布课程视频 |
| `video:play_published` | `student` | 学生端播放已发布视频 |
| `feedback:submit` | `student` | #19 学生对已发布且已确认的字幕或章节提交错误反馈 |

审核页使用 `GET /api/courses/{course_id}/videos/{video_id}/preview`，学生端使用同一视频的 `/playback`。每次请求（含 `Range`）先校验会话和本课角色，再查视频归属和状态。未登录或会话失效返回 `401`，无对应权限返回 `403`。权限通过后，视频不存在、属于其他课程或状态不允许访问时统一返回 `404 VIDEO_NOT_FOUND`。

教师和助教可以在已上传列表看到草稿，只有视频进入 `pending_review` 或 `published` 才能预览。预览只读取原视频。已发布视频回到待审核后，教师和助教仍可预览，学生播放请求返回 `404`，重新发布后恢复。

v0.3 的学生检索、上下文、完整字幕、章节目录、字幕/章节定位与反馈提交同样先校验会话和课程角色，再按课程归属、`published` 状态和 `confirmed` 内容过滤。重审期间学生端返回 `404`/`409`，撤权后同一会话的下一次请求返回 `403`；检索结果、命中数和上下文均不计入未发布或其他课程内容。

## 调用方式

业务模块在读写课程资源前调用统一入口，不自行查询 `course_members`，也不依赖前端隐藏按钮：

```python
from app.permissions import CourseAction, require_course_permission

role = require_course_permission(engine, identity, course_id, CourseAction.VIDEO_UPLOAD)
```

- `identity` 来自登录会话（`FR-CRS-01`），只包含账号 ID 和账号名；接口不接受客户端提交的角色或权限字段，因此不存在通过请求体提权的路径。
- 返回值为解析出的课程角色，供需要区分教师和助教的后续逻辑使用。
- 创建课程另有 `require_course_creation_permission`；`courses.create_course` 在事务内再校验一次授权，缺少授权时不会写入课程。
- 课程列表与详情在读取课程信息的同一个查询中检查账号启用状态和课程成员关系。`GET /api/courses/{course_id}` 对无权访问和课程不存在统一返回 `403 FORBIDDEN`。撤销后，原会话的下一次请求按最新成员关系校验。 [Issue #27](https://github.com/onnisama/Course-Video-Intelligence/issues/27)

## 授权方式

- **创建课程权限**。`users.can_create_course` 默认 `false`，由组内确认教师资格后，由维护者执行管理命令授予或撤销，不提供 HTTP 接口：

  ```bash
  python -m app.grant_course_creation teacher1
  python -m app.grant_course_creation --revoke teacher1
  python -m app.grant_course_creation --list
  ```

  授权依据、首批教师名单和授予负责人由团队确认后记录在 [Issue #49](https://github.com/onnisama/Course-Video-Intelligence/issues/49)。撤销创建权限不影响已创建的课程和成员关系。
- **课程成员**。创建课程时写入创建者的 `teacher` 关系；多教师课程由初始化流程调用 `courses.add_course_teacher` 追加；学生和助教由 #24 的成员管理接口授予或撤销，服务端调用 `courses.grant_course_role`、`courses.revoke_course_role`，并在调用前完成 `course:manage_members` 校验。
- **与 #24 的衔接**。`grant_course_role` 返回 `CourseMembership`，其中 `created` 区分本次是新建还是更新角色：新建对应 `201`，更新对应 `200`，路由层不需要再查一次成员表。成员写操作在事务开始时锁定课程行（`SELECT ... FOR UPDATE`），并校验 `UPDATE`/`DELETE` 的影响行数，避免并发下的静默失败。
- **测试数据**。`python -m app.seed_course_roles` 在隔离的开发数据库创建 `teacher1`–`teacher3`、`assistant1`–`assistant3`、`student1`–`student3` 和一门合成课程，教师账号同时获得创建权限。9 个账号共用一个测试密码，密码不写入仓库：交互运行时按提示输入，非交互运行时通过 `SEED_TEST_PASSWORD` 环境变量传入，由组内私下约定。

## 错误映射

`app.courses` 的领域异常由路由层转换为统一的 `{"detail": {"code": "..."}}` 响应：

| 异常 | HTTP | 错误码 | 触发条件 |
|---|---|---|---|
| `PermissionDenied` | 403 | `FORBIDDEN` | 无该课程操作权限，或课程不存在且调用者无权确认其存在 |
| `CourseNotFound` | 404 | `COURSE_NOT_FOUND` | 调用者有权管理课程，但目标课程不存在 |
| `UserNotFound` | 404 | `USER_NOT_FOUND` | 目标账号不存在或已停用 |
| `MemberNotFound` | 404 | `MEMBER_NOT_FOUND` | 目标账号不是该课程成员 |
| `TeacherRoleImmutable` | 409 | `CANNOT_MODIFY_TEACHER_ROLE` | 试图修改或撤销课程教师关系 |

`require_course_permission` 对「课程不存在」和「不是课程成员」返回同一个 403，响应不区分两种情况，避免通过错误码探测课程是否存在。

## 不变量

1. 同一账号在同一门课程中只有一条成员关系，重复授予更新角色。
2. 课程教师关系不能通过成员管理修改或撤销，避免课程失去教师。
3. 撤销成员关系立即生效，服务端下一次校验即拒绝；其他课程的权限不受影响。
4. 账号停用后，即使成员关系仍在，也不再解析出课程角色。
5. 课程内角色只来自数据库，不来自请求参数、Cookie 或前端状态。

## 边界

- 发布状态（草稿、待审核、已发布）不属于角色权限。学生端播放、检索和章节跳转须在角色校验通过后再校验目标视频的发布状态，见 #18、#27。
- 学生提交反馈时除 `feedback:submit` 外，还须校验目标属于本课已发布视频且内容已确认；教师和助教查看、处理反馈复用 `content:review`，不能代替学生提交反馈。见 #19。
- 本模块只提供数据模型、成员关系读写和权限判定，课程创建与编辑接口见 #48，成员管理接口见 #24，学生课程入口见 #25。

## #27 联调验收

- 课程列表与详情的接口回归覆盖非成员读取和未登录访问。教师通过 #24 的成员管理接口撤销学生或助教权限后，原会话读取本课详情返回 `403`，列表仅保留其他获授权课程，其他课程详情仍可读取。
- 视频列表和播放接口接入后，逐项验证未登录、跨课程、未发布内容和撤销后直接请求播放链接的访问限制。 [#9 上传](https://github.com/onnisama/Course-Video-Intelligence/issues/9) · [#10 已上传视频](https://github.com/onnisama/Course-Video-Intelligence/issues/10) · [#25 学生课程入口](https://github.com/onnisama/Course-Video-Intelligence/issues/25)
- 审核和检索接口接入后，验证跨课程写入被拒绝且数据无变化。检索结果与命中数只统计本课已发布且调用者有权读取的内容。 [#18 审核发布](https://github.com/onnisama/Course-Video-Intelligence/issues/18) · [#28 课内字幕检索](https://github.com/onnisama/Course-Video-Intelligence/issues/28)
- v0.3 闭环：新增[跨模块权限闭环回归](../../backend/tests/test_permission_closure.py)与[验收记录](../testing/issue-27/README.md)，覆盖 `V3-07` 的跨课程隔离、未发布内容隔离、越权写入不落库、重审隔离/重新发布恢复以及学生/助教撤权；自动化在 SQLite 与隔离 PostgreSQL 17.12 均通过。
