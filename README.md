# AI 课程视频结构化管理与智能检索平台

## 项目简介

高校课程录播和教学视频包含大量课堂知识，但视频通常以连续音视频形式呈现。学生复习时，可能需要反复拖动进度条寻找某个知识点；教师和助教也可能需要花费时间整理字幕、章节和课程内容。

这是同济大学《软件工程课程设计》项目，建设一个面向高校课程场景的课程视频结构化管理与智能检索平台。系统通过视频管理、语音识别、自然语言处理和文本检索，将课程视频转化为可检索、可定位、可维护的学习资源。

项目以 SRS v1.0 为需求基线，已发布 [v0.1 基础平台](https://github.com/onnisama/Course-Video-Intelligence/releases/tag/v0.1)。在概要设计的基础上，[详细设计规约](docs/design/详细设计规约.md)说明 v0.2 如何生成、校对和发布课程内容。v0.3 将支持课内检索、跳转和反馈。

### 项目目标

1. 为教师提供课程、视频和处理任务的统一管理能力。
2. 将课程视频中的语音内容转换为带时间戳的字幕。
3. 辅助生成课程章节、章节摘要等结构化内容，并支持人工审核和修订。
4. 支持学生按关键词检索课程内容，并定位到视频中的对应时间点。
5. 建立清晰的角色权限、处理状态、异常反馈和数据管理机制。
6. 通过可运行的 Web 系统验证业务流程，并形成符合课程要求的工程文档与过程记录。

### 目标用户

| 用户角色 | 主要目标 | 典型操作 |
|---|---|---|
| 教师 | 管理课程和教学视频，审核 AI 生成内容 | 创建课程、上传视频、查看处理状态、审核字幕与章节 |
| 助教 | 协助维护课程资源 | 校对字幕、修订章节、协助整理课程内容 |
| 学生 | 高效观看和复习课程视频 | 浏览课程、观看视频、搜索知识点、跳转到对应时间 |
| 平台管理员（按需纳入） | 维护平台运行与账号权限 | 管理用户、角色和平台配置 |

## 核心业务流程

1. 教师创建课程并上传课程视频，系统保存原文件和元数据，视频初始为草稿。
2. 教师确认允许阿里云百炼处理音频、同济大学 AI 平台处理字幕文本后发起生成。后端在受理和实际外发时复核授权。
3. 后端用 FFmpeg 提取音频，流式发送给百炼 Fun-ASR。后端按返回的字词时间戳、停顿和标点切分字幕，换算到原视频时间轴。
4. 学校平台 DeepSeek 先校正带序号的字幕，再根据完整校正稿生成章节和摘要。单批调用两次，长视频可分批校正。后端根据各章引用的字幕计算起止时间。
5. 完整结果进入待审核后，教师或助教校对并确认字幕和章节，由教师发布。
6. 学生在获授权的课程中观看已发布的视频、检索字幕并跳转到对应时间点。

## 功能范围

| 模块 | 初步功能 | 优先级 |
|---|---|---|
| 用户与权限 | 登录、退出、角色识别、课程资源访问控制 | 核心 |
| 课程管理 | 创建课程、编辑课程、管理课程成员 | 核心 |
| 视频管理 | 视频上传、元数据管理、视频播放 | 核心 |
| 媒体处理 | 音频提取、处理任务创建、状态查询、失败重试 | 核心 |
| 字幕管理 | ASR 字幕生成、时间戳展示、字幕人工修订 | 核心 |
| 章节与摘要 | AI 生成候选章节和摘要、人工审核与确认 | 核心 |
| 内容检索 | 字幕关键词检索、搜索结果定位、视频时间戳跳转 | 核心 |
| 学习辅助 | 时间点笔记、收藏或观看进度 | 可选，调研后确认 |

### 课程设计交付范围

三轮迭代依次交付基础平台、生成与审核、检索与反馈。各轮的负责人、依赖和验收标准见[迭代计划](docs/planning/迭代计划.md)。

暂不将以下内容列为课程设计必做范围：

- 在线直播、实时课堂和复杂教务管理；
- 自研语音识别或大语言模型；
- 完整的考试、成绩和作业管理系统；
- 原生移动端应用；
- 复杂知识图谱、全量课件 OCR 和多模态问答；
- 面向大规模商业用户的高可用与多地域部署。

新增功能应先评估课程价值、用户证据、实现成本和对核心闭环的影响，再决定是否纳入迭代。

## 项目章程与过程模型

- **立项状态** · 已提交[选题 Issue #1](https://github.com/onnisama/Course-Video-Intelligence/issues/1)，教师审核结论待记录。
- **项目目标与范围** · 见上文的项目目标、核心业务流程和课程设计交付范围。
- **团队与职责** · 四人团队，项目经理协调进度和检查点，需求分析师组织调研及需求文档编写。详细分工见[团队角色与分工](docs/roles-and-responsibilities.md)。
- **过程模型与风险** · 采用迭代增量过程，按 v0.1、v0.2、v0.3 三个增量交付，每个增量通过 Milestone、验收和回顾闭环。交付计划见[计划交付增量](docs/project-implementation.md#计划交付增量)，技术风险与应对见[概要设计规约 §7](docs/design/概要设计规约.md#7-架构选型与设计取舍)和 [ADR-001](docs/adr/ADR-001-系统架构选型.md)。

## 技术方案

技术选型与架构取舍见 [ADR-001 系统架构选型](docs/adr/ADR-001-系统架构选型.md)；系统组成见[概要设计规约](docs/design/概要设计规约.md)与[系统架构图](docs/design/系统架构图.png)。

### 技术栈

| 层次 | 技术 | 主要用途 |
|---|---|---|
| 前端 | Vue 3、Vite、TypeScript | Web 页面与交互 |
| Web 入口 | Nginx | 同源托管前端，反向代理 `/api/` 与视频分段请求 |
| 后端 | Python 3.13、FastAPI | 业务接口、权限控制、任务编排和 AI 服务接入 |
| 数据校验 | Pydantic（随 FastAPI） | API 请求与响应校验 |
| 数据访问 | SQLAlchemy Core、Alembic | 数据库访问和迁移 |
| 关系数据库 | PostgreSQL 17 | 用户、课程、视频元数据、字幕、章节、任务等结构化数据 |
| 媒体处理 | FFmpeg | 视频信息读取和音频提取 |
| AI 服务 | 阿里云百炼 `fun-asr-realtime`、学校平台 `DeepSeek-V4.1-Flash` | 流式转写、字幕校正、分章与摘要 |
| 视频播放 | HTML5 Video、HTTP Range | 视频播放与时间戳定位 |
| 文件存储 | `video_data` 卷（挂载 `/app/media`） | 保存原视频；数据库只保存 `storage_key` |
| 容器与部署 | Docker、Docker Compose、GitHub Actions | 统一开发、部署和持续集成 |
| 测试 | Pytest、Node.js 内置测试运行器 | 后端和前端测试 |
| 协作与 CI | GitHub Issues、Pull Requests、GitHub Actions | 任务跟踪、代码评审和自动化测试 |

### 系统架构

系统采用前后端分离的分层单体架构，详见[概要设计规约 §2](docs/design/概要设计规约.md#2-系统总体架构)和[系统架构图](docs/design/系统架构图.png)。

- **前端层**：Vue 3 单页应用，负责课程管理、视频播放、字幕展示、内容检索和审核交互。
- **Web 入口**：Nginx 同源托管前端并反代 API，写操作校验 `Origin`。
- **后端业务层**：FastAPI 按业务模块组织，统一校验会话与课程权限，处理课程、视频、生成任务、审核发布、检索定位及反馈。
- **媒体处理**：在 FastAPI 进程内以后台任务运行，用 FFmpeg 提取音频，经适配器调用 ASR/LLM，校验并保存整批结果。
- **数据层**：PostgreSQL 保存业务记录，`video_data` 卷保存原视频，数据库通过 `storage_key` 关联文件。
- **外部服务**仅由后端适配器访问。百炼接收获准音频，学校平台接收编号字幕和必要指令。接收方不明或与教师确认的平台不一致时，系统阻止外发并提示教师重新确认。R1 对照实验、选型依据和限制见 [ADR-001 §7.1](docs/adr/ADR-001-系统架构选型.md#71-asr-与-llm-服务选型)。

视频文件与关系型数据库中的业务元数据分开管理。数据库保存文件标识、存储位置、大小、格式和处理状态等信息，不默认将大体积视频二进制内容直接存入关系数据库。

## 本地运行

每位组员可在自己的电脑上按下面顺序启动并验收登录、课程和视频管理功能。首次使用从仓库根目录开始；每段命令注明了执行目录。

### 环境要求

| 工具 | 版本 | 说明 |
|---|---|---|
| Python | 3.13 | 后端运行时 |
| Node.js | 24 | 前端构建与开发服务器 |
| pnpm | 11.1.1 | 前端包管理器，版本由 `frontend/package.json` 的 `packageManager` 字段固定 |
| Docker Compose | 支持 `up --wait` | 启动本地 PostgreSQL |
| FFmpeg / ffprobe | 支持 H.264 和 AAC | 上传时用 `ffprobe` 检查数据包、用 `ffmpeg` 解码验证，Docker 后端镜像已内置两者 |

### 1. 启动本地 PostgreSQL

启动 Docker。首次使用时将仓库根目录的 `.env.example` 复制为 `.env`，填写自己的本地开发数据库密码 `POSTGRES_PASSWORD`。已有 `.env` 时沿用现有配置。默认端口为 `5432`，被占用时可在 `.env` 中修改 `POSTGRES_PORT`。

```bash
docker compose up -d --wait db
docker compose ps db
```

容器状态应为 `healthy`。本机后端通过 `127.0.0.1` 和 `.env` 中的端口连接。

执行 `docker compose down` 可停止开发数据库，数据保存在 `postgres_data` 命名卷中。用户名、库名和密码在数据卷首次初始化时生效。

### 2. 安装后端依赖

从仓库根目录进入 `backend/`，创建虚拟环境。已有 `.venv` 时直接激活。

```bash
cd backend
python -m venv .venv
```

Windows PowerShell 使用 `.venv` 下的激活脚本：

```powershell
.\.venv\Scripts\Activate.ps1
```

macOS 或 Linux 使用 `source .venv/bin/activate`。激活后，在 `backend/` 下安装依赖。若 Windows 终端限制运行激活脚本，可把下文的 `python` 改为 `.\.venv\Scripts\python.exe`。

```bash
python -m pip install -r requirements-dev.txt
```

### 3. 执行迁移并创建本地测试账号

保持在 `backend/`，连接本地 PostgreSQL 并将数据库迁移到当前分支的最新版本。后端和 Alembic 都读取仓库根目录的 `.env`，进程环境变量优先。如果本地数据库密码含 `$`、`#` 或空格，在 `.env` 中用单引号包住该值。

```bash
python -m app.database
python -m alembic upgrade head
python -m alembic current --check-heads
```

连接检查应输出 `1`，迁移状态应显示 `0010 (head)`。前五次迁移建立账号、登录会话、课程、课程成员和视频表，并支持上传幂等校验。`0006` 新增视频外发授权表，`0007` 新增生成任务表，`0008` 新增字幕片段和章节表并为视频补充时长字段，`0009` 新增审核提交记录表、修订留痕表并为视频补充发布时间和内容版本字段，`0010` 为外发授权补充教师确认的接收平台字段。测试账号通过下列命令另行创建。

在同一个 `backend/` 终端创建本地测试账号。按提示自设测试密码，输入时终端不会显示字符。已有同名测试账号时，可用原密码登录，或换一个测试账号名。

```bash
python -m app.seed_auth_account demo-user
```

需要教师、助教和学生三种课程角色时，改用下列命令一次创建 9 个合成账号（`teacher1`–`teacher3`、`assistant1`–`assistant3`、`student1`–`student3`）、一门课程及其成员关系。三个教师账号同时获得创建课程的权限。该命令只用于隔离的开发数据库。

```bash
python -m app.seed_course_roles --course 合成课程
```

9 个账号共用一个测试密码。密码不写入仓库：交互运行时按提示输入，非交互运行时通过 `SEED_TEST_PASSWORD` 环境变量传入。密码由组内私下约定。

需要单独给某个账号授予或撤销创建课程的权限时使用下列命令，`--list` 可查看当前已获授权的账号：

```bash
python -m app.grant_course_creation teacher1
python -m app.grant_course_creation --revoke teacher1
python -m app.grant_course_creation --list
```

### 4. 启动后端和前端

在当前 `backend/` 终端启动 FastAPI，并保持终端运行。

```bash
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

另开一个终端，从仓库根目录进入 `frontend/`。

```bash
cd frontend
pnpm install --frozen-lockfile
pnpm run dev
```

### 5. 验收登录与退出

浏览器打开 <http://127.0.0.1:5173>，服务正常时直接显示登录页或已有会话的课程页，连接失败时可点击「重新检查」。登录和退出使用此同源前端入口。若 Vite 报端口 `5173` 被占用，释放端口后再启动。

开发模式可在登录页展开「填充演示账号」，可选填本地初始化时设置的测试密码，再选择合成账号。填充后仍需手动登录。生产构建不提供该入口。

1. 使用测试账号和错误密码登录，确认页面显示登录错误。
2. 使用正确密码登录，确认顶栏身份标签显示输入的测试账号名。
3. 刷新页面，确认仍显示该账号。
4. 点击「退出登录」再刷新，确认回到登录页。此时访问 <http://127.0.0.1:5173/api/auth/me> 应得到 `401`，响应错误码为 `AUTH_REQUIRED`。

`/api/health` 用于检查后端响应，登录验收以这四步为准。登录会话默认有效 8 小时，退出撤销当前会话。使用 HTTP 客户端向登录或退出接口发 POST 时，`Origin` 须与前端入口一致。

如果同一浏览器通过同一主机名访问多个实例，即使端口不同，也要为每个实例在 `.env` 或进程环境中设置不同的 `AUTH_COOKIE_NAME` 并重启后端。本地默认 `coursemind_session`。更换实例的 Cookie 名称后，重新登录该实例即可继续使用。

在已激活虚拟环境的 `backend/` 下运行 `python -m pytest -q`，可自动验证错误凭据、跨源请求拦截和退出后旧会话失效。

### 6. 验收课程的创建与编辑

用 `python -m app.seed_course_roles` 生成的账号登录后，「我的课程」列出当前账号加入的课程及课程内角色。教师可以创建课程，并重命名自己管理的课程。

1. 以 `teacher1` 登录，确认列表包含合成课程，角色显示「教师」。
2. 在「新建课程」输入名称并提交，确认列表出现该课程，名称已去除首尾空格。
3. 从列表点击该课程的「管理课程」，在「设置」页签核对当前名称，改成新名称并保存。确认列表和页面刷新后均为新名称。
4. 以 `student1` 登录，确认只能看到自己加入的课程，没有「管理课程」入口。直接向 `POST /api/courses` 提交时服务端返回 `403`，错误码为 `FORBIDDEN`。

未登录访问 `/api/courses` 返回 `401 AUTH_REQUIRED`；创建和编辑请求的 `Origin` 与前端入口不一致时返回 `403 ORIGIN_FORBIDDEN`；课程名称为空或超过 200 个字符时返回 `422 INVALID_REQUEST`。

其他前端命令：

```bash
pnpm run typecheck   # TypeScript 类型检查
pnpm run build       # 类型检查 + 生产构建，产物在 frontend/dist/
```

### 7. 验收视频上传与列表

直接在本机运行 FastAPI 时，在仓库根目录的 `.env` 中将 `VIDEO_STORAGE_DIR` 设为仓库外的可写绝对路径。运行 `ffprobe -version` 和 `ffmpeg -version` 检查两项工具，也可以用 `FFPROBE_PATH` 和 `FFMPEG_PATH` 分别指定可执行文件路径。修改环境变量后重启后端。使用容器时，按[本地容器验收步骤](deploy/README.md#本地验收视频上传与列表)启动。

在临时目录用 FFmpeg 生成一段合成样片，或选用已有的合规 MP4 样片。

```bash
ffmpeg -f lavfi -i "testsrc2=size=1280x720:rate=25" -f lavfi -i "sine=frequency=440:sample_rate=48000" -t 8 -c:v libx264 -crf 18 -pix_fmt yuv420p -c:a aac sample-upload.mp4
```

1. 用 `teacher1` 登录，在合成课程点「管理课程」→「上传视频」，上传样片。上传返回 `201`，列表自动刷新，显示视频名称、上传日期、「尚未生成」和「草稿」。打开「详情」核对原文件名和完整上传时间。
2. 用 `assistant1` 登录，在同一课程点「查看视频」，核对同一条上传记录。仅有学生权限的 `student1` 无法查询管理侧列表，直接请求该列表应返回 `403 FORBIDDEN`。
3. 分别检查格式不支持、音视频数据缺失、末包截断和音视频载荷损坏导致解码错误的样片。预期返回 `415 UNSUPPORTED_VIDEO_FORMAT`，页面提示支持的格式，列表条数保持原值，存储目录不新增正式文件或临时文件。在 `backend/` 运行 `python -m pytest tests/test_mp4_packets.py` 可用普通及分片 MP4 自动复测截断和比特翻转。
4. 在隔离环境把 `VIDEO_MAX_UPLOAD_BYTES` 改成小于合规样片大小的值，重启后端，再上传同一份样片。预期返回 `413 VIDEO_TOO_LARGE`，页面提示单文件上限，列表条数保持原值。测试后恢复原配置。
5. 在隔离环境模拟后端已入库、浏览器未收到成功回执。每轮换一份样片，分别验证直接重试、重选同一文件、改回原标题、同一标签页刷新或重新进入课程后重试。刷新后需重新选择文件并填写原标题。核对两次请求的 `Idempotency-Key` 和视频 ID 相同，列表、数据库和存储目录各只新增一份。
6. 用标题 A 上传并丢失回执，再用标题 B 提交并模拟 `503`，改回 A 后应取回最初的回执。收到成功回执后，主动再次上传相同文件和标题应创建新记录。

未确认回执按账号、课程、原文件名、文件内容和去除首尾空格的标题区分。当前标签页的 `sessionStorage` 只保存摘要和随机键，确认成功后移除对应条目。浏览器禁用存储时，当前页面仍可重试，刷新后无法恢复原键。

与 #24 的成员管理联调时，用同一个助教会话查询两门课程。课程 A 授权前返回 `403`，授权后返回 `200`，撤销后再次返回 `403`。该会话对另一个已获授权的课程仍能查询。

单文件上限仍以 **1 GiB（1,073,741,824 字节）** 为候选值。由团队在目标联调环境用接近上限的合成文件验证上传和存储后定案。 [#9 上传](https://github.com/onnisama/Course-Video-Intelligence/issues/9) · [#10 视频列表](https://github.com/onnisama/Course-Video-Intelligence/issues/10)

### 8. 验收审核预览

在隔离的本地环境用第 7 步的合成样片上传三条视频，记下响应里的 `course_id` 和 `video_id`。保留一条草稿，在测试库中按视频 ID 将另两条的 `videos.video_status` 分别预置为 `pending_review` 和 `published`。预置状态只用于接口联调。

1. 用本课教师或助教账号登录。将同源播放器的 `src` 设为 `/api/courses/{course_id}/videos/{video_id}/preview`，用实际 ID 填入路径。待审核、已发布视频都能播放、暂停和跳转到第 5 秒。草稿返回 `404`。
2. 请求同一地址时带上 `Range: bytes=0-1023`，应返回 `206`、`Content-Range: bytes 0-1023/文件总字节数` 和 1024 字节内容。从文件末尾之后请求返回 `416`。教师撤销助教权限后，用原助教会话重新请求完整视频或分段，两者都应返回 `403`。已缓冲画面不能用于判断撤权是否生效。
3. 学生请求 `/preview` 始终返回 `403`。将已发布视频切回待审核再重新发布，学生原 `/playback` 地址的有效分段请求依次返回 `206 → 404 → 206`，教师预览始终可用。

在 `backend/` 运行 `python -m pytest tests/test_video_preview.py tests/test_student_videos.py tests/test_courses.py` 可复测角色、视频状态和分段响应。参见 [#87](https://github.com/onnisama/Course-Video-Intelligence/issues/87) 和[课程权限说明](docs/design/course-permissions.md)。

### 本地验证字幕与章节生成（#86）

安装后端开发依赖并将 `ffmpeg`、`ffprobe` 加入 PATH，在 `backend/` 运行以下命令。测试使用临时目录和隔离的 SQLite 内存库，无需共享数据库或 AI 服务密钥。缺少媒体工具时，带样片的测试会跳过。

```bash
python -m pytest -q -rs -m "not postgres" tests/test_video_generation.py tests/test_generation_runner.py tests/test_generation_tasks.py tests/test_processing_authorization.py tests/test_tongji_generation.py tests/test_bailian_asr.py
```

[接口联调测试](backend/tests/test_generation_tasks.py)中的 `test_media_handoff` 将 12 秒合成 MP4 上传到课程，先验证无授权时拒绝创建任务，再确认授权并发起生成。FFmpeg 实际提取单声道 16 kHz 音频。[模拟服务](backend/tests/generation_sample.py)返回两条字幕（0–5 秒、5–12 秒）和一个带摘要的章节（0–12 秒）。任务成功后，视频进入待审核，教师可分段预览原视频。其余场景验证语音识别超时、转写后撤权、原视频重试和回报中断恢复。

[音频边界测试](backend/tests/test_video_generation.py)用实际提取的 WAV 时长作为末条字幕终点，覆盖音轨从头开始和延迟 2 秒两种情况。提取时扣除音轨相对视频起点的偏移，按剩余时长裁掉超出视频末尾的 AAC 填充采样。字幕终点仍须在视频时长内。

[百炼联调测试](backend/tests/test_generation_tasks.py)中的 `test_bailian_handoff` 使用真实上传、抽音和数据库写入，以本地 WebSocket 和 HTTP 替身模拟模型。测试按视频和授权 ID 提供已确认的接收方，覆盖传输中撤权、转写后续签、校正后撤权、编号错误和章节不完整。缺少接收方或接收方不匹配时，首次生成和重试都返回 `409 AUTHORIZATION_SCOPE_INSUFFICIENT`，不建任务。设置指向隔离测试库的 `TEST_POSTGRES_URL` 后运行 `python -m pytest -m postgres` 可检查 PostgreSQL 行为。自动化测试不调用真实 AI 服务。

**百炼 Fun-ASR 和学校 DeepSeek**

[选型依据与实验记录](https://github.com/onnisama/Course-Video-Intelligence/issues/99#issuecomment-8083492657)及 [ADR-001 §7.1](https://github.com/onnisama/Course-Video-Intelligence/blob/8d01885/docs/adr/ADR-001-系统架构选型.md#L156)说明了模型、处理阶段和验收边界。

**外发授权。** [#26](https://github.com/onnisama/Course-Video-Intelligence/issues/26) 通过 [0010 迁移](backend/alembic/versions/0010_processing_authorization_recipients.py)保存教师确认的接收平台（`recipients`）。音频由阿里云百炼接收（`asr=bailian`），带序号的字幕文本由同济大学 AI 平台接收（`llm=tongji`）。[应用入口](backend/app/main.py)向[处理器](backend/app/generation_providers.py)传入 `processing_authorization.recipients_for(db, video_id, authorization_id)`，只读取该视频绑定的、未撤销且未过期的授权。

历史授权的接收平台留空，须由教师重新确认。首次生成或重试时，如果已有授权未记录平台或平台不匹配，接口返回 `409 AUTHORIZATION_SCOPE_INSUFFICIENT`，不创建任务。已受理的任务在外发前再次核对原授权。若教师中途撤销或更换授权，系统停止后续外发，记录失败并保留草稿和原视频。不要用部署配置或测试数据替教师补填接收平台。

| 后端配置 | 用途 |
|---|---|
| `GENERATION_PROVIDER=tongji`、`ASR_PROVIDER=bailian` | 须同时指定。任一缺失或不匹配时不受理任务，不切换接收平台 |
| `TONGJI_AGI_API_KEY` | 仅用于学校的 DeepSeek-V4.1-Flash |
| `BAILIAN_WORKSPACE_ID`、`BAILIAN_API_KEY` | 同一北京地域工作空间的 ID（以 `ws-` 开头）及密钥 |
| `BAILIAN_ASR_MODEL=fun-asr-realtime` | 唯一支持的语音模型 |
| `BAILIAN_ASR_TIMEOUT_SECONDS`、`DEEPSEEK_TIMEOUT_SECONDS` | 流式任务总超时默认 900 秒，DeepSeek 单次读取超时默认 180 秒。可设 1 至 1800 的整数秒 |

在后端进程或工作树根目录未跟踪的 `.env` 中配置。百炼工作空间 ID 格式错误或任一服务的超时设置无效时，后端记录警告并暂停受理首次生成和重试。健康检查和已发布视频播放仍可用。修正配置后重启后端。

只用已获准的 MP4 验证。教师确认授权后发起生成，成功时视频进入待审核，字幕和章节均为待确认。失败时保留草稿、原视频和失败记录，清理临时音频，不自动重发。

[百炼适配器](backend/app/bailian_asr.py)通过[北京地域 WebSocket 接口](https://help.aliyun.com/zh/model-studio/fun-asr-realtime-websocket-api)发送 16 kHz 单声道 16 位 PCM，每包最多 100 毫秒音频。建连前、握手后首包前、每发满 10 秒音频后的下一包前，以及每次向学校发送文本前均复核原任务和授权。仅采纳带字词时间戳的最终识别结果，按标点、停顿和长度在词边界断句，加上音轨起点偏移。不发送原视频、文件名或用户标识。

识别请求开启 `heartbeat`，持续发送静音音频时保持连接，心跳事件不计入字幕。若百炼报告请求超时，教师会看到「语音识别超时，请稍后重试」，后端停止本次处理，不调用 DeepSeek。

[学校适配器](backend/app/tongji_generation.py)先按序校正字幕，再根据完整校正稿分章并生成摘要。单批共 2 次请求。每批最多 50 条、8,000 个正文字符，分为 K 批时共 K + 1 次。原始稿和校正稿的正文各限 12 万字符。校正只替换同一编号的文字，时间戳保持不变。编号缺失、重复、乱序或新增均停止处理。章节首尾编号须连续覆盖全部字幕，章节时间由后端计算。长视频仍需用获准的真实样片校准超时及分批参数。

**联调配置**

- PostgreSQL 需先应用 [0007 任务迁移](backend/alembic/versions/0007_generation_tasks.py)、[0008 内容迁移](backend/alembic/versions/0008_generation_content.py)、[0009 审核迁移](backend/alembic/versions/0009_review_and_publish.py) 和 [0010 接收平台迁移](backend/alembic/versions/0010_processing_authorization_recipients.py)。旧视频的时长保留为 `NULL`。在独立的本地测试库运行 `python -m alembic upgrade head` 后，用 `python -m alembic current --check-heads` 检查版本。
- 测试通过 `create_app(generation_processor=partial(run_generation, asr=asr, llm=llm))` 注入模拟服务。默认启动不启用模拟服务。未配置处理器时，满足受理条件的生成请求返回 `503 VIDEO_SERVICE_UNAVAILABLE`，不创建任务。
- 后端启动时和运行期间都会核对已受理的任务，即使生成服务已停用。结果完整时恢复到待审核，结果不完整且已超时时标记失败并保留草稿。恢复过程不重新调用模型或写入字幕、章节。
- 首次生成和原视频重试共用 [`run_generation`](backend/app/generation_runner.py)。任务模块在受理事务提交后派发请求，处理器在提取音频前按任务绑定的授权 ID 核对完整范围，在发送音频、发送字幕前分别核对当前尝试并调用 `check_send`。续签只对新尝试生效。
- 字幕、章节标题和摘要包含 NUL 字符时，整批结果校验失败。含 NUL 的字幕不会发送给章节生成服务。服务超时、调用异常和结果校验失败时，警告日志仅记录任务 ID、服务类型、失败类别和耗时，不记录课程内容、凭据或原始异常。

| 处理器返回值 | 任务模块的处理 |
|---|---|
| `GenerationSuccess` | 时长、字幕和章节已整批提交。核对视频、任务、批次、数量和时间范围后，同时将任务标为成功、视频转为待审核。 |
| `GenerationFailure` | 保存可向教师展示的失败原因，保留草稿和原视频。重试创建新任务。 |
| `ignored` | 重复或过期的派发直接结束，不改状态。 |
| `reconcile` | 已有内容或提交结果不确定，由恢复任务核对数据库。恢复前不重发、不开放审核。 |

[处理器测试](backend/tests/test_generation_runner.py)另行验证进程内重复派发、批次约束和事务回滚。合成样片验证处理流程，真实转写和摘要质量另用获准样片评估。

### 9. 验收字幕校对与审核页

按上节「本地验证字幕与章节生成」配置隔离环境并注入模拟服务，用合成视频验证以下流程。

1. 教师上传后可暂存草稿。在视频列表选择「生成字幕与章节」，核对接收平台、数据及用途，按需设置授权期限。取消时不保存授权，也不创建任务。
2. 勾选声明并点击「确认授权并开始生成」。页面先保存本次确认的接收平台（音频交给阿里云百炼，带序号的字幕交给同济大学 AI 平台），再核对任务与授权并提交一次生成请求。历史授权缺少平台或与本次平台不一致时，首次生成和重试都需要教师重新确认。只想保存或调整授权时，从「详情」进入「管理授权」。选择「仅语音识别」时只保存百炼的音频处理授权，不提交生成任务。
3. 「生成进度」显示「处理中」时，视频仍是「草稿」。失败后检查原因。授权有效时可选择「使用原视频重试」，授权失效时先点「重新授权」，核对后点击「确认授权并重试」。生成成功后应显示「已就绪」和「待审核」。
4. 教师选择「审核内容」，助教选择「校对内容」。点击时间码核对原声，修改文本或时间后保存。已发布的视频可通过「查看视频」进入预览。修改已发布的内容须同意暂停学生访问，重新确认、发布后才会恢复。

审核页复用 0008 的生成结果表，另需 D 的审核稿、内容版本及修订日志。未接通时不提供模拟业务响应。可用[隔离走查与验收记录](docs/testing/issue-77/README.md)中的合成样例验证 UI 与字幕保存。

### 10. 验收学生字幕搜索

学生进入课程，在「课程合集」旁选择「字幕搜索」。输入关键词可查看本课匹配的视频、字幕和时间点。展开结果查看相邻字幕，点击时间点重新查询最新位置。

当前可用[搜索前端走查](docs/testing/issue-28/README.md)验证交互。检索、上下文及定位服务的对接进度见该页，测试数据仅由隔离浏览器提供。

### 持续集成

`.github/workflows/ci.yml` 在 push 和 Pull Request 时运行 OpenAPI 契约校验、后端测试、数据库连接与迁移检查、前端类型检查与构建。后端任务使用专用的临时 PostgreSQL 服务，校验连接、执行迁移并检查所有最新版本均已应用。

组内服务器的启动、验证和回滚步骤见[联调环境部署说明](deploy/README.md)。

## Ubuntu 服务器生产部署

使用 `docker-compose.prod.yml` 运行前端、FastAPI 和 PostgreSQL。Vue 构建产物由 Nginx 提供，浏览器通过同源的 `/api/` 访问 FastAPI。Nginx 保留请求的 `/api/` 路径，前端深链接则回退到 `index.html`。入口只发布 `80:80`，FastAPI 和 PostgreSQL 使用容器内网。生产环境使用独立的 `postgres_data` 和 `video_data` 命名卷。视频存储、上传限制和样片检查见[容器验收步骤](deploy/README.md#本地验收视频上传与列表)。

### 1. 检出待部署的代码

在已安装 Git、Docker Engine 和 Docker Compose 的 Ubuntu 服务器上执行。以下以部署最新 `main` 为例。由团队确认 `git rev-parse HEAD` 输出的 SHA，再开始部署。已有部署目录时，进目录检查 `git status --short`，再从 `git fetch` 开始。

```bash
git clone https://github.com/onnisama/Course-Video-Intelligence.git
cd Course-Video-Intelligence
git fetch origin main
git switch --detach origin/main
git rev-parse HEAD
docker compose version
```

### 2. 配置环境、构建并迁移

首次部署时执行下面的命令，并用文本编辑器在 `.env.production` 中设置专用的 `POSTGRES_PASSWORD` 和 `PROD_IMAGE_TAG`。建议用第 1 步确认的提交 SHA 作为镜像标签。容器内的数据库地址固定为 `db:5432`，模板中的 `POSTGRES_HOST` 和 `POSTGRES_PORT` 供本地开发使用。启动 Web 容器前，确认 ECS 的 TCP `80` 入方向规则仍限制在获准范围内。升级已有数据库前，由团队确认备份和迁移方案。

生产 Compose 模板默认使用 `coursemind_production_session`。同一个浏览器主机上的其他实例可在各自的环境文件设置不同的 `AUTH_COOKIE_NAME`。

```bash
umask 077
if [ ! -f .env.production ]; then cp .env.example .env.production; fi
chmod 600 .env.production
```

```bash
dc() { docker compose --env-file .env.production -f docker-compose.prod.yml "$@"; }
dc config --quiet &&
dc build &&
dc up -d --wait db &&
dc run --rm -T backend python -m alembic upgrade head &&
dc run --rm -T backend python -m alembic current --check-heads &&
dc up -d --wait
```

如果服务器无法获取构建依赖，可以在同架构构建机上用相同的代码和 `PROD_IMAGE_TAG` 执行 `dc build`。以提交 SHA 作为镜像标签时，可以这样导出镜像：

```bash
tag=$(git rev-parse HEAD)
docker pull postgres:17.12-bookworm
docker image save -o course-video-images.tar \
  "course-video-production-backend:$tag" \
  "course-video-production-web:$tag" \
  postgres:17.12-bookworm
```

通过授权的 SSH 通道把镜像包传到服务器，再执行 `docker image load -i course-video-images.tar`。服务器使用相同的 `PROD_IMAGE_TAG` 并跳过构建。启动服务时使用 `up -d --wait --no-build --pull never`，一次性迁移命令使用 `run --rm -T --pull never`。

### 3. 验收并放行组内访问

先在服务器上验证服务。预期三个容器均为 `healthy`，健康接口返回 `{"status":"ok"}`，数据库查询返回 `1`，迁移版本与代码一致。

```bash
dc ps
curl -fsS http://127.0.0.1/api/health
dc exec -T backend python -m app.database
dc exec -T backend python -m alembic current --check-heads
```

### 4. 停止和回滚

使用 `dc down` 停止服务，生产数据库数据保留在本项目的命名卷中。恢复时用同一份 `.env.production` 执行 `dc up -d --wait --no-build --pull never`。应用回滚时检出前一个已验收的提交，并在 `.env.production` 选择该版本的镜像标签。由团队确认数据库兼容性后启动并复跑第 3 步。

## 仓库与文档

项目文档按课程阶段归档，完整目录见[文档索引](docs/README.md)。

[用户故事 Issue](https://github.com/onnisama/Course-Video-Intelligence/issues?q=is%3Aissue%20label%3Astory) · [SRS v1.0 Release](https://github.com/onnisama/Course-Video-Intelligence/releases/tag/srs-v1.0) · [里程碑](https://github.com/onnisama/Course-Video-Intelligence/milestones) · [版本标签（Tags）](https://github.com/onnisama/Course-Video-Intelligence/tags) · [CI 状态与运行记录](https://github.com/onnisama/Course-Video-Intelligence/actions/workflows/ci.yml)

- **项目与过程** · [项目实施与协作说明](docs/project-implementation.md)、[团队角色与分工](docs/roles-and-responsibilities.md)、[AI 使用规约与使用记录](docs/AI-usage.md)、[AGENTS.md](AGENTS.md)、[课程要求](docs/requirements/)、[阶段个人作业](docs/homework/)。
- **需求与分析** · [软件需求规约（SRS）](docs/srs/SRS.md)（[PDF](docs/srs/SRS.pdf)）、[需求追溯矩阵](docs/srs/需求追溯矩阵.md)、[全组用例图](docs/srs/全组用例图.png)、[需求调研与竞品分析报告](docs/research/课程视频平台需求调研与竞品分析报告.md)、[分析模型源文件](models/)。
- **概要设计** · [概要设计规约](docs/design/概要设计规约.md)、[ADR-001 系统架构选型](docs/adr/ADR-001-系统架构选型.md)、[系统架构图](docs/design/系统架构图.png)、[数据库总体设计](docs/design/数据库总体设计.md)、[数据库 ER 图](docs/design/数据库ER图.png)、[接口设计说明](docs/design/接口设计说明.md)。
- **详细设计与部署** · [详细设计规约](docs/design/详细设计规约.md)、[四份构件设计](docs/design/components/)、[AI 视频处理顺序图](docs/design/components/AI视频处理-顺序图.png)、[系统部署图](docs/design/部署图.png)、[设计评审讨论（PR #98）](https://github.com/onnisama/Course-Video-Intelligence/pull/98)。
- **v0.1 实现契约** · [数据库 ER 图](docs/design/database-er.md)、[OpenAPI 接口契约](docs/design/openapi.yaml)、[角色与权限](docs/design/course-permissions.md)。
- **工程规范** · [工程实现规范](docs/engineering-guidelines.md)、[开发计划与分工](docs/development-plan-and-task-division.md)。
- **迭代与验收** · [迭代计划](docs/planning/迭代计划.md)、[全组测试计划](docs/testing/测试计划.md)、[v0.1 测试计划](docs/testing/v0.1-test-plan.md)、[v0.1 验收报告目录](docs/testing/v0.1-acceptance/README.md)。
