# 组内联调环境

从项目根目录进入 `deploy/`。复制 `.env.example` 为 `.env`，填入联调专用的 `POSTGRES_PASSWORD`，并将文件权限设为仅部署账号可读写。`INTEGRATION_PORT` 默认是 `18080`。`INTEGRATION_IMAGE_TAG` 用于标记这次应用镜像，部署时记录代码提交和镜像标签。

个人预览模板默认使用 `coursemind_preview_session`，组员环境所用的生产模板默认使用 `coursemind_production_session`。同一主机名下的实例即使端口不同，也要使用不同的 Cookie 名。需要另选名称时，在对应环境文件设置 `AUTH_COOKIE_NAME`，再按该环境的 Compose 发布流程重新创建后端容器。部署含此次配置的版本前，管理员按现有流程核对 `source-path` 所指检出的 Compose 与发布提交一致。

## 可选的字幕与章节生成服务

功能分支可以先在本机验证。共享环境按 `main` 的发布流程部署。发布前，管理员须将目标环境的 Compose 文件与本次提交同步，部署脚本会校验文件内容。个人预览用 `deploy/compose.yaml`，组员联调用 `docker-compose.prod.yml`。

后端须同时指定 `ASR_PROVIDER=bailian` 和 `GENERATION_PROVIDER=tongji`，配置 `BAILIAN_WORKSPACE_ID`、`BAILIAN_API_KEY`、`BAILIAN_ASR_MODEL=fun-asr-realtime` 和 `TONGJI_AGI_API_KEY`。允许后端通过 WSS 访问百炼北京工作空间，通过 HTTPS 访问学校 DeepSeek。任一平台未启用时不自动回退到其他平台。

启用前须接入授权模块按视频和授权 ID 查询的真实接收方。当前未提供该查询时，首次生成与重试均会拒绝仅有服务类别的授权。教师须明确同意阿里云百炼处理音频、同济大学 AI 平台处理字幕。不要沿用接收方不明的旧授权。

这些变量只传入后端。用 `docker compose config --quiet` 验证配置，再重新创建后端容器。不要打印含凭据的解析结果。默认关闭生成时，上传和播放仍可使用。

首次验证使用合成或获准的样片，先确认外发授权，再检查生成进度和待审核结果。服务返回限流提示时先核对额度，避免重复提交。流式转写、校正分批与超时参数见[本地验证字幕与章节生成](../README.md#本地验证字幕与章节生成86)。

## 启动与验收

```bash
docker compose config --quiet
docker compose build
docker compose up -d --wait db
docker compose run --rm backend python -m app.database
docker compose run --rm backend python -m alembic upgrade head
docker compose run --rm backend python -m alembic current --check-heads
docker compose up -d --wait
docker compose ps
curl -fsS http://127.0.0.1:18080/
curl -fsS http://127.0.0.1:18080/api/health
```

三个服务应显示 `healthy`。数据库检查输出 `1`，迁移检查显示当前版本，`/api/health` 返回 `{"status":"ok"}`。若修改了 `INTEGRATION_PORT`，用相应端口访问。前端入口仅监听服务器回环地址。PostgreSQL 与 FastAPI 共用独立的内部网络。组内入口按团队确认的访问方式配置。

如果服务器无法拉取镜像，可在相同 CPU 架构且能访问镜像仓库的机器上构建，导出相同标签的前后端镜像及 PostgreSQL 镜像，再在目标机用 `docker image load` 导入。启动命令加 `--no-build --pull never`，一次性检查使用 `docker compose run --rm --pull never`。

## 本地验收视频上传与列表

联调和生产 Compose 将视频卷 `video_data` 挂载到后端的 `/app/media`，容器用户 `10001:10001` 拥有目录读写权限。后端镜像内置 `ffprobe` 和 `ffmpeg`。视频文件和 PostgreSQL 数据分别持久化。

文件传输结束后，后端先检查容器和数据包（最多 60 秒），再完整解码音视频轨道（最多 300 秒）。解码结果直接丢弃，校验通过后才保存原文件并入库。耗时与时长、分辨率、编码和可用 CPU 有关。解码器能正常解码的比特变化可能无法检出。

每个后端进程最多同时校验两个文件。校验繁忙、工具不可用或超时返回 `503`，检出损坏返回 `415`。Nginx 对课程视频上传和列表共用路径设置 `proxy_read_timeout 420s`，为校验及文件读写留出时间。若前方还有其他代理，联调时也要核对其等待时间。

后端和 Nginx 共用 `VIDEO_MAX_UPLOAD_BYTES`，默认候选值为 **1 GiB（1,073,741,824 字节）**。Nginx 在 `/api/courses/{course_id}/videos` 对完整请求体额外预留 2 MiB。网关或后端因上传超限返回 `413` 时，页面显示该配置值对应的单文件上限。

在本机的 `deploy/` 目录将 `.env.example` 另存为 `.env.video-check`。设置本地测试数据库密码、空闲的 `INTEGRATION_PORT`、`INTEGRATION_IMAGE_TAG=video-check` 和独立的 `AUTH_COOKIE_NAME`。用独立项目创建本地数据库和视频卷。

```text
docker compose -p cvi-video-check --env-file .env.video-check build
docker compose -p cvi-video-check --env-file .env.video-check up -d --wait db
docker compose -p cvi-video-check --env-file .env.video-check run --rm backend python -m alembic upgrade head
docker compose -p cvi-video-check --env-file .env.video-check run --rm backend python -m app.seed_course_roles
docker compose -p cvi-video-check --env-file .env.video-check up -d --wait
docker compose -p cvi-video-check --env-file .env.video-check exec -T backend ffprobe -version
docker compose -p cvi-video-check --env-file .env.video-check exec -T backend ffmpeg -version
docker compose -p cvi-video-check --env-file .env.video-check exec -T backend sh -ec 'test -w /app/media'
docker compose -p cvi-video-check --env-file .env.video-check exec -T web nginx -t
```

首次运行种子命令时按提示设置测试账号密码。用本地 Web 端口打开页面，执行[上传和列表的验收场景](../README.md#7-验收视频上传与列表)。测试修改上限时，在 `.env.video-check` 更新变量，再依次重建后端和 Web，使两处配置一起生效。分别检查文件大小超出单文件上限、请求体超出 Nginx 上限的情况。两条路径都应返回带 `max_size_bytes` 的 JSON `413`，页面应显示相同的上限。

```text
docker compose -p cvi-video-check --env-file .env.video-check up -d --wait --no-deps --force-recreate backend
docker compose -p cvi-video-check --env-file .env.video-check up -d --wait --no-deps --force-recreate web
docker compose -p cvi-video-check --env-file .env.video-check exec -T backend find /app/media -type f
```

重建前后核对样片文件仍在同一卷内，并在页面刷新后核对同一条上传记录。完成后执行 `docker compose -p cvi-video-check --env-file .env.video-check down`，以便下次用同一项目重验。

## 手动发布到个人预览环境

[#37](https://github.com/onnisama/Course-Video-Intelligence/issues/37) 的首阶段使用 `course-video-integration` 项目及服务器回环地址 `127.0.0.1:18080`。工作流手动触发，检查该次 `main` 提交的 push CI 已成功，以完整 SHA 发布两张 GHCR 镜像，并按镜像摘要部署。组员入口 `18081` 的自动发布须在预览验收后由团队确认。

### 首次配置

1. 经团队确认后，由服务器管理员创建专用 `coursemind-deploy` 账号，使用独立 SSH 密钥。部署公钥由管理员添加，账号使用公钥认证，无其他登录方式、额外 sudo 权限或 `docker` 组成员资格。使用公钥的强制命令，仅运行预览脚本。

   ```text
   restrict,command="/usr/bin/sudo -n /usr/local/sbin/coursemind-preview-deploy" <专用部署公钥>
   ```

2. 管理员从已评审的 `main` 检出安装脚本。使用 `visudo -f /etc/sudoers.d/coursemind-preview` 保存下列单条规则，执行 `visudo -c` 核验。脚本、预览 Compose、`/opt/course-video-integration/source-path` 及其引用的检出目录均由管理员维护，部署账号无写权限。复用该目录原有 `.env` 和运行中的预览数据库，检查原预览首页与健康检查已经返回 HTTP 200。

   ```bash
   sudo install -o root -g root -m 0755 deploy/preview-deploy.sh /usr/local/sbin/coursemind-preview-deploy
   ```

   ```sudoers
   coursemind-deploy ALL=(root) NOPASSWD: /usr/local/sbin/coursemind-preview-deploy ""
   ```

3. 在 GitHub 创建 `preview` 环境，将部署分支限制为 `main`，按团队约定配置审核人。在环境的 Secrets 录入 `PREVIEW_SSH_HOST`（服务器地址）、`PREVIEW_SSH_KEY`（专用私钥）和 `PREVIEW_SSH_KNOWN_HOSTS`（经管理员核对指纹的服务器主机公钥，使用 `known_hosts` 格式）。保证 Actions 运行器可连接已有 SSH 服务，服务器可访问 GHCR。若镜像包已存在，需在其 **Manage Actions access** 确认本仓库有相应发布与拉取权限。[GitHub 环境配置](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments) · [GitHub 容器仓库](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)

### 触发与验收

合并后等待 `main` 的 CI 通过，再在 GitHub **Actions → 联调部署 → Run workflow** 选择 `main`，或运行 `gh workflow run deploy-preview.yml --ref main`。在对应运行记录核对 CI 链接、提交 SHA、两张镜像摘要与部署结果。如果 Compose 已修改，先按[准备已评审的 Compose](#准备已评审的-compose)更新预览环境的部署来源。

部署前用候选镜像运行 `SELECT 1` 和 `alembic current --check-heads`。切换后在正在运行的新后端容器中执行同样的只读检查，两项都通过才记录部署成功。切换后检查失败则回滚。如果发现数据库版本不匹配，由团队评审迁移后再重试。

用既有管理员 SSH 入口转发 `18080` 后，在浏览器打开 `http://127.0.0.1:18080/`，检查网页，以及 `/api/health` 的 HTTP 200 和 `{"status":"ok"}`。管理员在服务器对比部署前后的数据库容器 ID 和挂载卷。首次正式启用前，在隔离环境使用健康检查失败的测试镜像演练一次，核对工作流标记失败、上版镜像恢复、原数据库容器和卷仍在，以及首页与健康检查恢复 HTTP 200。

### 处理部署失败

切换前失败时清理本次临时目录，现有应用继续运行。切换后失败时用本机原有镜像重建前后端，回滚结果写入 Actions 日志。`/opt/course-video-integration/preview-images.yaml` 保存脚本当前选择的镜像，管理员手工执行 Compose 时应把它作为第二个 `-f` 文件。若日志显示回滚也失败，由管理员根据 Actions 日志确认上一版的镜像引用，检查数据库兼容性，再用同一项目、`.env` 和原卷恢复前后端。部署和回滚期间保留上一版镜像供本机使用。

## 自动发布到组员联调环境

启用后，`CI` 在 `main` 的 push 上成功完成时，工作流使用该次 CI 检查过的提交发布 GHCR 镜像。同一环境的发布串行执行，队列最多保留 100 个等待任务，旧提交的 CI 晚结束时也会排队。构建前和连接服务器前均核对该提交仍是 `main` 最新提交，过时的运行会记录跳过。手动触发继续发布到个人预览环境 `18080`。

### 首次启用

1. 经团队确认，由管理员从已评审的 `main` 安装脚本，并为 `coursemind-integration-deploy` 配置独立的部署密钥。该账号只使用下列强制命令，无其他登录方式、额外 sudo 权限或 `docker` 组成员资格。使用 `visudo -f /etc/sudoers.d/coursemind-integration` 保存规则并用 `visudo -c` 核验。

   ```bash
   sudo install -o root -g root -m 0755 deploy/preview-deploy.sh /usr/local/sbin/coursemind-integration-deploy
   ```

   ```text
   restrict,command="/usr/bin/sudo -n /usr/local/sbin/coursemind-integration-deploy integration" <专用部署公钥>
   ```

   ```sudoers
   coursemind-integration-deploy ALL=(root) NOPASSWD: /usr/local/sbin/coursemind-integration-deploy integration
   ```

2. 按[准备已评审的 Compose](#准备已评审的-compose)设置 `/opt/course-video-prod-trial` 的 `source-path`。该目录、部署脚本、`.env` 和 `loopback.yaml` 由管理员维护。继续使用 `course-video-prod-trial` 项目及其现有数据库卷。`loopback.yaml` 用 `!override` 将 Web 端口覆盖为 `127.0.0.1:18081:80`，脚本会检查生效配置，只允许这个映射。管理员手工操作该项目时，在基础 Compose 和 `loopback.yaml` 后追加生成的 `integration-images.yaml` 作为第三个 `-f` 文件。

3. 在 GitHub 创建 `integration` 环境，部署分支限制为 `main`。在该环境录入 `INTEGRATION_SSH_HOST`、`INTEGRATION_SSH_KEY` 和 `INTEGRATION_SSH_KNOWN_HOSTS`，分别使用服务器地址、组员联调专用私钥和经管理员核对的 `known_hosts` 主机公钥。准备完毕后，将仓库 Actions 变量 `INTEGRATION_CD_ENABLED` 设为 `true`。需要暂停自动发布时，将该变量改为 `false`。

### 验收

启用后等待下一次 `main` 更新并通过 CI。如果设置变量时当前 `main` 的 CI 已结束，可以在该 `main` 提交对应的 **push CI** 页面重新运行 CI，触发首次自动部署。核对部署日志里的上游 CI、完整提交 SHA 和两张镜像摘要，以及服务器实际运行的镜像和部署前后的数据库容器与卷。通过组员原有 SSH 隧道打开 `18081` 对应页面，确认首页和 `/api/health` 返回 HTTP 200。发布脚本在切换前和切换后检查连库及迁移版本，新版本健康检查或数据库检查失败时自动回滚应用镜像。数据库需要迁移时由团队单独评审和执行。

## 准备已评审的 Compose

Compose 文件变化时，由管理员按环境选定已评审的提交。在服务器进入管理员维护的 Git 检出目录，确认该目录包含准备脚本，且 `HEAD` 是要投放的完整提交。以下是组员联调的命令。

```bash
approved_checkout=$(pwd -P)
revision=$(git rev-parse HEAD)
sudo bash deploy/stage-compose.sh integration /opt/course-video-prod-trial "$approved_checkout" "$revision"
```

个人预览使用 `preview /opt/course-video-integration`，组员联调使用 `integration /opt/course-video-prod-trial`。脚本在锁定前核对目标与实际目录。获得该环境的部署锁后，脚本读取提交中的 Compose，用原有 `.env` 和覆盖文件渲染配置，并按正式部署的同一规则校验端口。只有 Web 可以发布目标环境对应的回环 TCP 端口（预览 `18080`、联调 `18081`），映射到容器 `80`。校验通过后按提交归档并原子切换 `source-path`，输出提交和 Compose SHA-256 摘要。同一提交可重复准备，目标、配置或端口校验失败时保留原指针。

准备命令供管理员使用。CD 继续按 `main` 的 Compose 摘要和允许的回环端口检查部署，并独立核验迁移状态。若因为尚未准备新 Compose 而失败，完成准备后重跑失败的部署任务。若候选镜像要求数据库迁移，按团队审批流程备份、迁移并验证数据库后再重跑。 新版部署诊断随 `preview-deploy.sh` 生效，由管理员按对应环境的安装步骤更新服务器上的命令。

### 宿主机入口超时

当容器显示 `healthy`、宿主机 `18081` 却超时时，依次核对容器内健康检查、宿主机监听和发往 Web 容器的路由。个人预览使用对应的容器、网络和 `18080`。

```bash
curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:18081/api/health
docker exec course-video-prod-trial-web-1 wget -qO- http://127.0.0.1/api/health
ss -ltnp '( sport = :18081 )'
docker inspect --format '{{json .NetworkSettings.Networks}}' course-video-prod-trial-web-1
docker network inspect --format '{{.Id}} {{json .IPAM.Config}}' course-video-prod-trial_default
```

对查到的容器 IPv4 地址运行 `ip -4 route get`。如果流量进入 VPN 设备，以组员联调环境的默认 Docker 网桥为例，可核对其地址和主路由表。

```bash
read -r network_id subnet gateway < <(docker network inspect \
    --format '{{.Id}} {{(index .IPAM.Config 0).Subnet}} {{(index .IPAM.Config 0).Gateway}}' \
    course-video-prod-trial_default)
bridge="br-${network_id:0:12}"
ip -4 addr show dev "$bridge"
ip -4 route show table main exact "$subnet"
```

如果网络使用自定义网桥名，从 `docker network inspect` 的 `Options` 核对实际接口。确认该网桥仍持有这个 IPv4 网关，且主路由表缺失对应的直连子网后，管理员可执行 `sudo ip -4 route add "$subnet" dev "$bridge" scope link src "$gateway"`。重新检查容器 IP 的路由，以及宿主机上的首页和 `/api/health`。如果 VPN 重连会再次移除路由，由团队评审宿主机网络的持久化配置。

## 停止与回滚

用 `docker compose down` 停止本项目，联调数据保存在本项目的命名卷中。恢复时使用同一份联调 `.env`，再运行 `docker compose up -d --wait`。版本回滚时使用此前验证通过的代码和镜像标签，确认数据库迁移与目标版本兼容后再切换，并复跑数据库和页面检查。
