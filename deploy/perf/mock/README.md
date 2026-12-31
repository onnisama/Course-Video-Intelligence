# #33 生成干扰对照

用独立课程中的合成视频制造后台生成负载，观察学生检索同一套 M-05 字幕时的延迟和错误率。只在隔离压测栈中启用。生产入口、数据库结构和检索代码均沿用原实现。

## 运行条件

与 [D 的压测套件（87c7664）](https://github.com/onnisama/Course-Video-Intelligence/tree/87c7664/deploy/perf) 配合使用。隔离栈需要同时包含该套件与本目录的文件，Compose 将本目录只读挂载到 `/app/perf_mock`。先按 `deploy/perf/README.md` 启动隔离栈，执行迁移、准备 M-05、导出 `manifest.json`，以 `PERF_MOCK_GENERATION=0` 取得空闲对照。仅使用隔离测试口令，禁止接入外部服务凭据。

在仓库根目录执行下列 Bash 命令。先在环境变量 `PERF_TEST_PASSWORD` 中设置造数时使用的测试口令。保留原项目名、数据库、媒体卷和端口。

```bash
set -e
: "${PERF_TEST_PASSWORD:?需要隔离测试口令}"
export PERF_TEST_PASSWORD
export PERF_MOCK_GENERATION=1 PERF_MOCK_PROCESSOR=mock_generation:build_processor
export PERF_MOCK_DELAY_SECONDS=96 PERF_MOCK_MAX_CONCURRENCY=2
dc=(docker compose -p course-video-perf -f deploy/perf/compose.perf.yaml --env-file deploy/perf/.env.perf)
out=data/local/perf-issue-33
mkdir -p "$out"
"${dc[@]}" up -d --wait --no-deps --force-recreate backend
"${dc[@]}" exec -T -e PERF_TEST_PASSWORD backend python /app/perf_mock/generation_load.py \
  prepare --count 5 --seconds 3600 > "$out/prepared.json"
course=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["course_id"])' "$out/prepared.json")
```

准备阶段生成一份与 M-03 媒体规格相同的纯色静音 H.264/AAC 视频，经教师上传接口创建 5 条独立记录，并分别设置测试授权。使用默认测试库 `course_perf`、默认 Cookie 和 `perf_teacher_01`。生成用的课程名以 `PERF33-生成干扰-` 开头。每次重新测试都要准备新草稿，上传和授权应在计时前完成。

## 同步启动

以下命令在同一本机的隔离栈上跑一轮。远端联调时由服务端启动生成，客户端收到首个 `perf33 submitted` 后立即用相同清单和负载开始预检，事先校准两端时间并记录网络拓扑。

```bash
"${dc[@]}" exec -T -e PERF_TEST_PASSWORD backend python /app/perf_mock/generation_load.py \
  run "$course" --interval 75 > "$out/generation.json" &
driver=$!
sleep 5
python backend/tests/perf_subtitle_search_runner.py run \
  --base-url http://127.0.0.1:18083 --manifest "$out/manifest.json" \
  --vus 20 --rounds 1 --warmup-seconds 60 --duration-seconds 300 \
  --topology 'local Docker -> web -> backend -> PostgreSQL' --output-dir "$out/active"
wait "$driver"
"${dc[@]}" logs --no-color --no-log-prefix backend | grep 'perf33 task=' > "$out/slots.log"
python deploy/perf/mock/check_window.py "$out/generation.json" "$out/active/summary.json" "$out/slots.log"
"${dc[@]}" exec -T backend python /app/backend/perf_subtitle_search_seed.py \
  --allow-non-loopback --export-manifest-only > "$out/manifest-after.json"
```

## 核对结果

- `generation.json` 记录任务受理至回报耗时。每个任务必须成功进入待审核，且所有字幕和章节均待确认。按 10 秒一条字幕、30 条一章，3600 秒视频应有 360 条字幕和 12 章。
- `slots.log` 记录获得执行名额后的起止时间。离线脚本只统计本轮的任务，要求整个客户端运行期（含预检、预热、计时和收尾）连续覆盖，且并发不超限。缺日志、超限或有空档均返回非零退出码。若有空档，调整启动时间或增加样片后重测。保留原轮次的输出。
- 对比前后清单中的 `target_course`、`students` 和 `queries`。目标课应仍有 16 个已发布视频、10,000 条已确认字幕，10 词预期命中数和首页内容一致。生成课新增的待审核字幕只增加全库总数。
- 报告分别列出空闲和生成期的 P95、最大耗时、错误率与任务实测耗时。单机的一轮对照只能用于联调，#33 正式验收另按 SRS §5.1 的环境和三轮要求执行。

## 模拟范围

`mock_generation.py` 复用真实派发、授权复核、FFmpeg 音频提取、结果校验及落库。以本地生成的转写、校正和分章结果代替百炼与学校模型的响应。固定等待按 60%、20%、20% 分摊，分批校正只等待一次。默认等待 30 秒（可设 0–600），每进程默认同时处理 1 个任务（可设 1–4）。示例中每 75 秒发出一个任务，5 个任务共覆盖约 396 秒，另加实际处理时间。此配置模拟等待期间的资源占用，不能用于估算真实模型的速度或转写准确率。

在 `backend` 下执行 `python -m pytest -q tests/test_perf_mock_generation.py`。完整回归需要 FFmpeg 和 FFprobe。样片、口令、数据库及原始压测数据留在本地。
