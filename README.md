# AI 课程视频结构化管理与智能检索平台

## 项目简介

高校课程录播和教学视频包含大量课堂知识，但视频通常以连续音视频形式呈现。学生复习时，可能需要反复拖动进度条寻找某个知识点；教师和助教也可能需要花费时间整理字幕、章节和课程内容。

这是同济大学《软件工程课程设计》项目，建设一个面向高校课程场景的课程视频结构化管理与智能检索平台。系统通过视频管理、语音识别、自然语言处理和文本检索，将课程视频转化为可检索、可定位、可维护的学习资源。

需求基线已通过调研、SRS v1.0 和需求追溯矩阵确认，并据此完成概要设计；项目按 v0.1、v0.2、v0.3 三个增量推进。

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

1. 教师创建课程并上传课程视频。
2. 系统保存视频及元数据，创建视频处理任务。
3. 后端提取音频，并调用第三方语音识别服务生成带时间戳的字幕。
4. 系统将字幕内容提交给大语言模型，生成候选章节和摘要。
5. 教师或具有相应权限的助教审核、修订并确认结构化内容。
6. 学生进入已授权课程，观看视频、检索字幕，并跳转到对应时间点。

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

课程设计拟分三个增量交付“课程管理—视频上传—字幕生成—章节审核—内容检索—时间戳跳转”的核心流程。各增量的范围见[计划交付增量](docs/project-implementation.md#计划交付增量)。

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
| AI 服务 | 外部 ASR API、LLM API（服务端 Provider Adapter） | 字幕识别、章节与摘要生成 |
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
- **外部服务**：仅通过服务端适配器调用 ASR/LLM，凭据不下发浏览器。

视频文件与关系型数据库中的业务元数据分开管理。数据库保存文件标识、存储位置、大小、格式和处理状态等信息，不默认将大体积视频二进制内容直接存入关系数据库。

## 本地运行

以下命令在仓库根目录执行。首次运行需安装依赖，之后可直接启动。

### 环境要求

| 工具 | 版本 | 说明 |
|---|---|---|
| Python | 3.13 | 后端运行时 |
| Node.js | 24 | 前端构建与开发服务器 |
| pnpm | 11.1.1 | 前端包管理器，版本由 `frontend/package.json` 的 `packageManager` 字段固定 |
| Docker Compose | 支持 `up --wait` | 启动本地 PostgreSQL |

### 启动本地 PostgreSQL

启动 Docker 后，首次使用时将根目录的 `.env.example` 复制为 `.env`，填写自己的本地开发密码 `POSTGRES_PASSWORD`。默认端口为 `5432`。如果端口已被占用，修改 `.env` 中的 `POSTGRES_PORT`。

```bash
docker compose up -d --wait db
docker compose ps db
docker compose exec db psql -h 127.0.0.1 -U course_video -d course_video -W -tAc 'SELECT 1'
```

容器状态应为 `healthy`。最后一条命令使用示例中的用户名和库名，输入本地密码后应输出 `1`。本机客户端使用 `127.0.0.1` 和 `.env` 中的 `POSTGRES_PORT` 连接。

执行 `docker compose down` 可停止开发数据库，数据保存在 `postgres_data` 命名卷中。用户名、库名和密码在数据卷首次初始化时生效。

### 启动后端

```bash
cd backend
python -m venv .venv

# Windows PowerShell
.venv\Scripts\Activate.ps1
# macOS / Linux
source .venv/bin/activate

python -m pip install -r requirements-dev.txt
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

验证健康检查：

```bash
curl http://127.0.0.1:8000/api/health
# {"status":"ok"}
```

运行后端测试：

```bash
cd backend
python -m pytest
```

### 检查后端数据库连接并执行迁移

启动 PostgreSQL 并安装后端依赖后，在 `backend/` 目录执行以下命令。后端和 Alembic 都读取仓库根目录的 `.env`，进程环境变量优先。`POSTGRES_HOST` 默认为 `127.0.0.1`。如果本地密码含 `$`、`#` 或空格，在 `.env` 中用单引号包住该值。

```bash
python -m app.database
python -m alembic upgrade head
python -m alembic current
```

连接检查应输出 `1`，迁移状态应显示 `0001 (head)`。`0001` 建立 Alembic 版本基线，业务表由后续功能的迁移创建。运行数据库集成检查时使用单独的本地或 CI 测试库。

### 启动前端

另开一个终端：

```bash
cd frontend
pnpm install
pnpm run dev
```

浏览器访问 <http://127.0.0.1:5173>。页面经 Vite 开发代理请求 `/api/health` 并显示后端连接状态；后端未启动时页面显示连接失败，可点击「重新检查」重试。若端口 5173 已被占用，Vite 会报错退出，释放端口后再启动。

其他前端命令：

```bash
pnpm run typecheck   # TypeScript 类型检查
pnpm run build       # 类型检查 + 生产构建，产物在 frontend/dist/
```

### 持续集成

`.github/workflows/ci.yml` 在 push 和 Pull Request 时运行后端测试、数据库连接与迁移检查、前端类型检查与构建。后端任务使用专用的临时 PostgreSQL 服务，校验连接、执行迁移并检查所有最新版本均已应用。

组内服务器的启动、验证和回滚步骤见[联调环境部署说明](deploy/README.md)。

## Ubuntu 服务器生产部署

使用 `docker-compose.prod.yml` 运行前端、FastAPI 和 PostgreSQL。Vue 构建产物由 Nginx 提供，浏览器通过同源的 `/api/` 访问 FastAPI。Nginx 保留请求的 `/api/` 路径，前端深链接则回退到 `index.html`。入口只发布 `80:80`，FastAPI 和 PostgreSQL 使用容器内网。PostgreSQL 的命名卷与本地和联调环境隔离。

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

确认公网发布条件和备案要求后，由部署负责人在阿里云 ECS 安全组添加 TCP `80` 入方向规则，授权范围按组内测试需要配置。复核 `8000` 和 `5432` 的入方向权限。随后请组员用浏览器打开服务器公网 IP，确认页面显示「连接成功」，并检查 `/api/health`。HTTP 暂用于课程组内测试，传输不具备 HTTPS 加密保护，测试使用合成数据。中国内地服务器通过公网 IP 提供 Web 服务也适用备案要求。 [阿里云安全组说明](https://help.aliyun.com/zh/ecs/user-guide/start-using-security-groups) · [阿里云 IP 网站备案说明](https://help.aliyun.com/zh/icp-filing/basic-icp-service/product-overview/icp-filing-requirements-for-a-regular-website)

### 4. 停止和回滚

使用 `dc down` 停止服务，生产数据库数据保留在本项目的命名卷中。恢复时用同一份 `.env.production` 执行 `dc up -d --wait --no-build --pull never`。应用回滚时检出前一个已验收的提交，并在 `.env.production` 选择该版本的镜像标签。由团队确认数据库兼容性后启动并复跑第 3 步。

## 仓库与文档

项目文档已按课程阶段归档，完整目录见[文档索引](docs/README.md)。

- **项目与过程**：[项目实施与协作说明](docs/project-implementation.md)、[团队角色与分工](docs/roles-and-responsibilities.md)、[AI 使用规约与使用记录](docs/AI-usage.md)、[AGENTS.md](AGENTS.md)、[课程要求](docs/requirements/)、[阶段个人作业](docs/homework/)。
- **需求与分析**：[软件需求规约（SRS）](docs/srs/SRS.md)（[PDF](docs/srs/SRS.pdf)）、[需求追溯矩阵](docs/srs/需求追溯矩阵.md)、[全组用例图](docs/srs/全组用例图.png)、[需求调研与竞品分析报告](docs/research/课程视频平台需求调研与竞品分析报告.md)、[分析模型源文件](models/)。
- **概要设计**：[概要设计规约](docs/design/概要设计规约.md)、[概要设计评审记录](docs/design/概要设计评审记录.md)、[ADR-001 系统架构选型](docs/adr/ADR-001-系统架构选型.md)、[系统架构图](docs/design/系统架构图.png)、[数据库总体设计](docs/design/数据库总体设计.md)、[数据库 ER 图](docs/design/数据库ER图.png)、[接口设计说明](docs/design/接口设计说明.md)。
- **工程规范**：[工程实现规范](docs/engineering-guidelines.md)、[开发计划与分工](docs/development-plan-and-task-division.md)。
- **测试与验收**：当前在 `dev` 分支的 [v0.1 测试计划](https://github.com/onnisama/Course-Video-Intelligence/blob/dev/docs/testing/v0.1-test-plan.md) 与 [v0.1 验收报告](https://github.com/onnisama/Course-Video-Intelligence/blob/dev/docs/testing/v0.1-acceptance/README.md)，随 v0.1 交付同步到 `main`。
