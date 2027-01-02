# 数据库 ER 图

当前覆盖 v0.1 的登录与退出（`FR-CRS-01` / `UC-CRS-01`）和课程角色与课程权限（`FR-CRS-02`、`FR-CRS-04`、`NFR-CRS-01`）。表结构对应 [Alembic 0002 迁移](../../backend/alembic/versions/0002_auth_sessions.py)和 [0003 迁移](../../backend/alembic/versions/0003_course_roles.py)。需求与验收见 [Issue #44](https://github.com/onnisama/Course-Video-Intelligence/issues/44)、[Issue #49](https://github.com/onnisama/Course-Video-Intelligence/issues/49)。HTTP 接口见 [OpenAPI 契约](openapi.yaml)，权限口径见[课程角色与权限](course-permissions.md)。

课程视频上传（`FR-VID-01` / `UC-VID-01`）的 `videos` 表对应 [0004](../../backend/alembic/versions/0004_videos.py) 和 [0005](../../backend/alembic/versions/0005_video_upload_idempotency.py) 迁移。 [Issue #9](https://github.com/onnisama/Course-Video-Intelligence/issues/9)

## 账号与登录会话

```mermaid
erDiagram
    users ||..o{ login_sessions : "建立"

    users {
        uuid id PK
        varchar(128) username UK
        text password_hash "Argon2id 哈希"
        boolean is_active
        boolean can_create_course "组内确认后授予"
    }

    login_sessions {
        uuid id PK
        uuid user_id FK
        varchar(64) token_digest UK "会话标识的 SHA-256 摘要"
        timestamptz expires_at
        timestamptz revoked_at "可空"
    }
```

- 一个账号可以有零个或多个会话，每个会话属于一个账号。`login_sessions.user_id` 引用 `users.id`，并建立 `ix_login_sessions_user_id` 索引。
- `revoked_at` 是图中唯一允许为空的字段。登录创建独立会话，默认八小时到期。退出填写当前会话的撤销时间，服务端校验账号状态、会话过期时间和撤销状态。
- `users.can_create_course` 默认 `false`，只由组内确认后的初始化脚本或受控管理操作授予。接口不读取客户端提交的权限字段，见[课程角色与权限](course-permissions.md)。

## 课程与课程成员

```mermaid
erDiagram
    users ||--o{ courses : "创建"
    courses ||--o{ course_members : "包含成员"
    users ||--o{ course_members : "参与课程"
    users ||--o{ course_members : "授予角色"

    courses {
        uuid id PK
        varchar(200) title
        uuid created_by FK
        timestamptz created_at
        timestamptz updated_at
    }

    course_members {
        uuid id PK
        uuid course_id FK
        uuid user_id FK
        varchar(32) role "teacher / ta / student"
        uuid granted_by FK
        timestamptz created_at
        timestamptz updated_at
    }
```

- 课程成员关系按课程记录账号角色，`uq_course_members_course_user` 保证同一账号在同一门课程中只有一条记录。重复授予同一账号会更新角色，不新增记录。
- 创建课程时，在同一事务内写入 `courses` 记录和创建者的 `teacher` 成员关系；没有 `can_create_course` 授权的账号无法创建课程。
- `ck_course_members_role` 限定角色取值为 `teacher`、`ta`、`student`。成员管理只授予和调整 `ta`、`student`；`teacher` 关系不能通过成员管理修改或撤销。
- 撤销成员权限删除对应记录，立即影响服务端权限校验，不影响该账号在其他课程中的权限。
- `uq_course_members_course_user` 的唯一索引前导列已覆盖按课程查询成员，另建 `ix_course_members_user_id` 支撑按账号查获授权课程，避免重复索引。
- `granted_by` 记录本次授予或调整角色的操作人，与 `user_id` 分别引用 `users.id`。
- 学生端播放和检索须同时校验课程权限和视频发布状态。 [课程视频状态约束](#课程视频)

## 课程视频

```mermaid
erDiagram
    courses ||..o{ videos : "包含视频"
    users ||..o{ videos : "上传"

    courses {
        uuid id PK
    }
    users {
        uuid id PK
    }
    videos {
        uuid video_id PK "服务端生成"
        uuid course_id FK "所属课程"
        uuid uploaded_by FK "上传人"
        text title "显示名称"
        text original_filename "原文件名"
        timestamptz uploaded_at "上传时间"
        text video_status "草稿、待审核、已发布"
        bigint size_bytes "实际文件字节数"
        text media_type "服务端校验后的媒体类型"
        text storage_key UK "文件存储相对标识"
        varchar(64) idempotency_key "上传幂等键，可空"
        numeric duration_seconds "视频时长，单位秒，未知时为空"
        timestamptz published_at "最近发布时间，可空"
        integer content_version "全片内容版本，默认 0"
    }
```

- 每条视频记录归属一门课程，由一个账号上传。`course_id` 引用 `courses.id`，`uploaded_by` 引用 `users.id`，上传人从登录会话取得。
- `idempotency_key` 和 `duration_seconds` 可为空，其余字段均为非空，`size_bytes` 大于零。`video_status` 取值为 `draft`、`pending_review`、`published`，新上传时写入 `draft`。
- `(course_id, uploaded_by, idempotency_key)` 唯一。未携带幂等键的记录存为 NULL。
- 按 `(course_id, uploaded_at)` 建立列表查询索引。上传时间相同时，查询按 `video_id` 固定顺序。
- 原视频存放在 `VIDEO_STORAGE_DIR` 指定的文件目录。数据库记录元数据和唯一的 `storage_key`，由服务端按课程 ID 和视频 ID 生成。
- v0.1 支持 MP4（H.264 视频、AAC 音频）。[PR #58 的本地联调](https://github.com/onnisama/Course-Video-Intelligence/pull/58#pullrequestreview-6320523870)已用合成样片验证正常播放、拖动进度条和分段读取（`206`）。
- 单文件大小上限由 `VIDEO_MAX_UPLOAD_BYTES` 按字节配置，候选值为 1 GiB（1,073,741,824 字节）。待在目标部署环境用接近上限的样片验证上传和存储后确定。

## 视频外发授权

```mermaid
erDiagram
    videos ||--o{ external_processing_authorizations : "授权外发"
    users ||--o{ external_processing_authorizations : "确认"
    users |o--o{ external_processing_authorizations : "撤销"
    external_processing_authorizations {
        uuid authorization_id PK
        uuid video_id FK
        uuid confirmed_by FK
        timestamptz confirmed_at
        text[] services
        text[] data_categories
        jsonb recipients "0010，可空"
        text purpose
        timestamptz valid_until "可空"
        timestamptz revoked_at "可空"
        uuid revoked_by FK "可空"
    }
```

- [0006 迁移](../../backend/alembic/versions/0006_processing_authorization.py)为每个视频保留授权历史。部分唯一索引限制每个视频最多一条未撤销记录。撤销时间与撤销人同时写入，续签在同一事务撤销旧记录并新增授权。
- 新授权的 `purpose` 存固定用途代码，`recipients` 存教师确认的接收平台映射（如 `{"asr":"bailian","llm":"tongji"}`）。[0010 迁移](../../backend/alembic/versions/0010_processing_authorization_recipients.py)新增可空 `jsonb` 列与 `CHECK` 约束，不回填历史记录。查询仍可读取历史文本与空 `recipients`，外发校验只接受符合本次任务用途且确认了接收平台的授权。
- `(authorization_id, video_id)` 唯一，供后续生成任务引用同一视频的授权。 [数据库总体设计 §3.4](数据库总体设计.md#34-外发授权约束) · [Issue #26](https://github.com/onnisama/Course-Video-Intelligence/issues/26)

## 视频生成尝试

```mermaid
erDiagram
    videos ||--o{ generation_tasks : "生成尝试"
    external_processing_authorizations ||--o{ generation_tasks : "本次授权"
    generation_tasks {
        uuid task_id PK
        uuid video_id FK
        uuid authorization_id FK
        integer attempt_no
        text progress
        text failure_reason "仅失败时填写"
        timestamptz started_at
        timestamptz finished_at "结束前为空"
    }
```

- [0007 迁移](../../backend/alembic/versions/0007_generation_tasks.py)在授权表之后创建任务表。`(authorization_id, video_id)` 复合外键保证任务与授权属于同一视频。
- `(video_id, attempt_no)` 唯一，按最大尝试序号查询当前任务。部分唯一索引保证同一视频最多一个 `processing` 任务。
- `(task_id, video_id)` 唯一，供 #86 的字幕及章节关联同一个任务批次。视频业务状态仍由 `videos.video_status` 保存。

## 字幕片段与章节

```mermaid
erDiagram
    videos ||--o{ subtitle_segments : "包含字幕"
    videos ||--o{ chapters : "包含章节"
    generation_tasks ||--o{ subtitle_segments : "生成批次"
    generation_tasks ||--o{ chapters : "生成批次"
    subtitle_segments {
        uuid segment_id PK
        uuid video_id FK
        uuid generation_task_id FK
        integer sequence_no
        text text
        numeric start_seconds
        numeric end_seconds
        text confirmation
        integer version
        timestamptz updated_at
    }
    chapters {
        uuid chapter_id PK
        uuid video_id FK
        uuid generation_task_id FK
        integer sequence_no
        text title
        text summary
        numeric start_seconds
        numeric end_seconds
        text confirmation
        integer version
        timestamptz updated_at
    }
```

- [0008 迁移](../../backend/alembic/versions/0008_generation_content.py)新增可空的 `videos.duration_seconds` 和两张内容表，保留历史视频。时长有值时为非负有限数。生成成功时，同一事务写入正时长、字幕片段、章节和摘要。
- 两表均以 `(generation_task_id, video_id)` 引用 `generation_tasks(task_id, video_id)`，阻止任务和视频错配。按 `generation_task_id` 建索引供任务恢复核对。
- 两表分别从 1 开始编号，`(video_id, sequence_no)` 唯一，另建 `(video_id, start_seconds, sequence_no)` 索引。数据库要求 `0 ≤ start_seconds < end_seconds` 且时间有限，写入事务再校验终点不超过视频时长。
- [0012 迁移](../../backend/alembic/versions/0012_subtitle_search_trgm_index.py)启用 PostgreSQL `pg_trgm` 扩展，并在 `subtitle_segments(text)` 建立部分 GIN 索引 `ix_subtitle_segments_text_trgm`（`USING gin (text public.gin_trgm_ops) WITH (fastupdate = off) WHERE confirmation = 'confirmed'`），避免 pending list 积压导致查询计划退化与尾延迟抖动，支撑课内字幕 `ILIKE` 检索性能（`NFR-SRC-01` / [#33](https://github.com/onnisama/Course-Video-Intelligence/issues/33)）。
- 去除首尾空白后，字幕、标题和摘要均须非空。标题最多 200 字，摘要最多 2000 字。新条目初始为 `pending`、版本 1。确认状态只允许 `pending` 和 `confirmed`，版本号至少为 1。

## 审核提交与修订留痕

```mermaid
erDiagram
    videos ||--o{ review_submissions : "审核提交"
    users ||--o{ review_submissions : "提交人"
    users ||--o{ revision_logs : "操作人"
    videos |o--o{ revision_logs : "视频级审核留痕"
    subtitle_segments |o--o{ revision_logs : "片段留痕"
    chapters |o--o{ revision_logs : "章节留痕"
    review_submissions {
        uuid submission_id PK
        uuid video_id FK
        uuid submitted_by FK
        timestamptz submitted_at
    }
    revision_logs {
        uuid revision_id PK
        uuid video_id FK "与 segment_id、chapter_id 三选一"
        uuid segment_id FK "与 video_id、chapter_id 三选一"
        uuid chapter_id FK "与 video_id、segment_id 三选一"
        text action "edit / confirm / publish"
        uuid operator_id FK
        jsonb old_value
        jsonb new_value
        timestamptz operated_at
    }
```

- [0009 迁移](../../backend/alembic/versions/0009_review_and_publish.py)为 `videos` 补充可空的 `published_at` 与默认 `0` 的非负整数 `content_version`，并建立 `review_submissions` 与 `revision_logs`（对应 [#17](https://github.com/onnisama/Course-Video-Intelligence/issues/17)、[#18](https://github.com/onnisama/Course-Video-Intelligence/issues/18)）。
- `review_submissions` 记录教师或助教的审核提交并按 `(video_id, submitted_at)` 建索引；允许在仍有待确认项时提交，不修改 `videos.video_status`。
- `revision_logs` 的 `video_id`、`segment_id`、`chapter_id` 外键均设为 `ON DELETE RESTRICT`，并通过检查约束强制三者恰有一个非空，同时限定 `edit` 仅指向片段或章节、`publish` 仅指向视频；对 `video_id`、`segment_id`、`chapter_id`、`operator_id` 分别按 `(外键, operated_at)` 建索引，支撑最近 20 条审核摘要读取及按内容或操作人追溯。

## 错误反馈

```mermaid
erDiagram
    users ||--o{ error_feedbacks : "提交"
    users |o--o{ error_feedbacks : "处理"
    subtitle_segments |o--o{ error_feedbacks : "关联片段"
    chapters |o--o{ error_feedbacks : "关联章节"
    error_feedbacks {
        uuid feedback_id PK
        uuid segment_id FK "与 chapter_id 二选一，ON DELETE RESTRICT"
        uuid chapter_id FK "与 segment_id 二选一，ON DELETE RESTRICT"
        uuid submitted_by FK
        text content "去除空白后 1 到 200 字"
        text status "pending / handled"
        timestamptz submitted_at
        uuid handled_by FK "可空"
        timestamptz handled_at "可空"
    }
```

- [0011 迁移](../../backend/alembic/versions/0011_error_feedbacks.py)创建 `error_feedbacks` 表（对应 [#19](https://github.com/onnisama/Course-Video-Intelligence/issues/19)，Alembic 迁移面向 PostgreSQL 执行，SQLite 仅通过 `models.metadata.create_all` 用于非 PG 单元测试）。表内遵循 3NF，不冗余存储 `video_id`、`course_id` 或内容原文；查询时按稳定目标 ID 关联读取视频信息与最新摘录。
- `segment_id` 与 `chapter_id` 外键均设为 `ON DELETE RESTRICT`，并通过 `ck_error_feedbacks_target` 保证二者恰有一个非空，防止已有反馈的目标被删除或同时关联两类目标。
- `ck_error_feedbacks_content` 按与 Python `str.strip()` 一致的全部 29 个 Unicode 空白码位裁剪并限定长度 1 到 200 字，`\x00` 与孤立 UTF-16 代理项由应用层校验拒绝；`ck_error_feedbacks_status` 与 `ck_error_feedbacks_handling` 约束状态仅取 `pending`/`handled`，且 `pending` 时 `handled_by`/`handled_at` 均为空、`handled` 时二者均非空。
- 两条部分唯一索引 `uq_error_feedbacks_pending_segment`（`(submitted_by, segment_id) WHERE status = 'pending' AND segment_id IS NOT NULL`）与 `uq_error_feedbacks_pending_chapter`（`(submitted_by, chapter_id) WHERE status = 'pending' AND chapter_id IS NOT NULL`）保证同一学生对同一目标同时最多保留一条未处理反馈，处理后可再次提交。另建 `ix_error_feedbacks_segment_id`、`ix_error_feedbacks_chapter_id` 与 `ix_error_feedbacks_status_submitted_at` 支撑关联查询与稳定分页。

## 更新方式

新增功能涉及表或关系时，先在对应 Issue 写清变更范围，再更新此图并关联设计评审。实现 PR 引用对应的设计，提交 Alembic 迁移和约束测试。图中使用实现采用的表名与列名。涉及接口变化时，同步更新 [OpenAPI 契约](openapi.yaml)。
