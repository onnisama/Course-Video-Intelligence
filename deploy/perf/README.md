# `#33` 课内字幕搜索性能压测隔离部署与执行指南

本目录与 `backend/tests/perf_subtitle_search_*.py` 共同构成 [SRS §5.1 NFR-SRC-01](../../docs/srs/SRS.md#51-性能) 与 [测试计划 §6.2](../../docs/testing/测试计划.md) 的可复现压测套件。

- **隔离保证**：独立 Compose 项目 `course-video-perf`、独立数据库卷 `perf_db`、独立媒体卷 `perf_media`、独立 Cookie `coursemind_perf_session`、仅监听回环 `127.0.0.1:18083`，不接触共享联调环境（`18081`）或个人预览/演示站（`18080` / `18082`）。
- **凭据安全**：测试口令仅通过环境变量 `PERF_POSTGRES_PASSWORD` 与 `PERF_TEST_PASSWORD` 传入，不写入仓库或 `manifest.json`；服务器公网地址与密钥不写入仓库或测试报告。

---

## 1. 服务端起栈与灌入 `M-05` 数据（本机 Docker 或测试主机）

在仓库根目录准备临时环境文件（例如仓库外或被忽略的 `deploy/perf/.env.perf`，勿提交到 Git）：

```bash
cat > deploy/perf/.env.perf <<'EOF'
PERF_POSTGRES_PASSWORD=replace-with-isolated-db-password
PERF_PORT=18083
PERF_IMAGE_TAG=perf
PERF_MOCK_GENERATION=0
EOF
```

启动隔离栈、执行迁移并验证健康检查：

```bash
docker compose -p course-video-perf -f deploy/perf/compose.perf.yaml --env-file deploy/perf/.env.perf up -d --build --wait
docker compose -p course-video-perf -f deploy/perf/compose.perf.yaml --env-file deploy/perf/.env.perf exec -T backend python -m app.database
docker compose -p course-video-perf -f deploy/perf/compose.perf.yaml --env-file deploy/perf/.env.perf exec -T backend python -m alembic upgrade head
docker compose -p course-video-perf -f deploy/perf/compose.perf.yaml --env-file deploy/perf/.env.perf exec -T backend python -m alembic current --check-heads
curl --noproxy '*' -fsS http://127.0.0.1:18083/api/health
```

在 `backend` 容器内灌入 `M-05`（1 课、16 个 95 分钟已发布视频、10,000 条已确认字幕、未发布与跨课干扰数据、20 个学生账号），并将预期真值清单导出到宿主机（不含密码）：

```bash
mkdir -p data/local/perf-issue-33
docker compose -p course-video-perf -f deploy/perf/compose.perf.yaml --env-file deploy/perf/.env.perf exec -T \
  -e PERF_TEST_PASSWORD='replace-with-isolated-test-password' \
  backend python /app/backend/perf_subtitle_search_seed.py --allow-non-loopback \
  > data/local/perf-issue-33/manifest.json
```

采集服务端环境元数据、PostgreSQL 参数与代表性查询的 `EXPLAIN (ANALYZE, BUFFERS)`：

```bash
COURSE_ID=$(python3 -c "import json; print(json.load(open('data/local/perf-issue-33/manifest.json'))['target_course']['course_id'])")
bash deploy/perf/collect_server_metrics.sh \
  --env-file deploy/perf/.env.perf \
  --phase pre \
  --course-id "$COURSE_ID" \
  > data/local/perf-issue-33/server_metrics_pre.txt
```

---

## 2. 独立客户端执行压测（本机直连或经 SSH 隧道）

若服务端在远端测试机，先确认转发密钥已临时放通 `127.0.0.1:18083`，在客户端机器开启隧道：

```bash
ssh -i <你的转发私钥> -o IdentitiesOnly=yes -o ExitOnForwardFailure=yes -N -L 127.0.0.1:28083:127.0.0.1:18083 <user>@<server>
```

### 2.1 短时摸底（1 分钟预热 + 2 分钟 20 并发）

```bash
PERF_TEST_PASSWORD='replace-with-isolated-test-password' \
python backend/tests/perf_subtitle_search_runner.py run \
  --base-url http://127.0.0.1:28083 \
  --manifest data/local/perf-issue-33/manifest.json \
  --output-dir data/local/perf-issue-33/smoke \
  --vus 20 \
  --rounds 1 \
  --warmup-seconds 60 \
  --duration-seconds 120 \
  --topology "local-client -> ssh-tunnel(28083->18083) -> nginx -> backend -> pg17"
```

### 2.2 正式三轮基线验收（3 × [1 分钟预热 + 5 分钟正式]）

```bash
PERF_TEST_PASSWORD='replace-with-isolated-test-password' \
python backend/tests/perf_subtitle_search_runner.py run \
  --base-url http://127.0.0.1:28083 \
  --manifest data/local/perf-issue-33/manifest.json \
  --output-dir data/local/perf-issue-33/formal \
  --vus 20 \
  --rounds 3 \
  --warmup-seconds 60 \
  --duration-seconds 300 \
  --topology "local-client -> ssh-tunnel(28083->18083) -> nginx -> backend -> pg17"
```

### 2.3 从原始样本离线复算统计与报告

```bash
python backend/tests/perf_subtitle_search_runner.py analyze \
  --input-dir data/local/perf-issue-33/formal
```

---

## 3. 生成任务干扰对照模式（对接 Mock 处理器）

与成员 C 对接时，将压测专用 Mock 处理器模块放入 `deploy/perf/mock/`（只读挂载为容器内 `/app/perf_mock`），在 `.env.perf` 中开启开关并仅重建 `backend`（复用同一 `perf_db` 数据卷）：

```bash
# 在 deploy/perf/.env.perf 中修改：
# PERF_MOCK_GENERATION=1
# PERF_MOCK_PROCESSOR=mock_generation:build_processor
# PERF_MOCK_DELAY_SECONDS=30
# PERF_MOCK_MAX_CONCURRENCY=1
# 注意：压测栈默认 WEB_CONCURRENCY=2（总连接上限 2 × (20 + 10) = 60 < PG 默认 100），
# 而 PERF_MOCK_MAX_CONCURRENCY 是单个 worker 进程内的并发槽上限；如需严格单进程控制请显式设置 WEB_CONCURRENCY=1。

docker compose -p course-video-perf -f deploy/perf/compose.perf.yaml --env-file deploy/perf/.env.perf \
  up -d --wait --no-deps --force-recreate backend
```

干扰用的测试视频建在**独立课程**下错峰触发，确保不改动检索目标课的 `M-05` 10,000 条字幕真值；随后用完全相同的 `--manifest` 与 20 并发配置执行对照轮次，比较空闲与生成期间的 P95、最大耗时与错误率。

---

## 4. 清理隔离环境

验收数据确认归档后，在服务端一键清除容器、网络与临时数据卷：

```bash
docker compose -p course-video-perf -f deploy/perf/compose.perf.yaml --env-file deploy/perf/.env.perf down -v
```
