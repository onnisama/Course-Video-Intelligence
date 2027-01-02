# #33 生成干扰对照

用独立课程中的合成视频制造后台生成负载，观察学生检索同一套 M-05 字幕时的延迟和错误率。只在隔离压测栈中启用。生产入口、数据库结构和检索代码均沿用原实现。

## 运行条件

与 [D 的压测套件（87c7664）](https://github.com/onnisama/Course-Video-Intelligence/tree/87c7664/deploy/perf) 配合使用。隔离栈需要同时包含该套件与本目录的文件，Compose 将本目录只读挂载到 `/app/perf_mock`。先按 `deploy/perf/README.md` 启动隔离栈，执行迁移、准备 M-05、导出 `manifest.json`，以 `PERF_MOCK_GENERATION=0` 取得空闲对照。仅使用隔离测试口令，禁止接入外部服务凭据。

在仓库根目录执行下列 Bash 命令。先在环境变量 `PERF_TEST_PASSWORD` 中设置造数时使用的测试口令。保留原项目名、数据库、媒体卷和端口。驱动会在登录前检查隔离配置。容器中以下变量必须未设置或为空。

- `BAILIAN_API_KEY`、`BAILIAN_WORKSPACE_ID`、`TONGJI_AGI_API_KEY`
- `AURABOT_ORIGIN`、`AURABOT_TOKEN`、`AURABOT_DSH_COOKIE`、`AURABOT_QQ_BINDINGS_PATH`

## 准备样片

每轮预热 60 秒、计时 300 秒。按固定等待 96 秒、并发上限 2、派发间隔 75 秒估算，给启动、预检和收尾另留 30 秒。按下表一起设置 `rounds` 和 `count`。

| 用途 | 轮数 `rounds` | 检索时长 | 样片数 `count` | 预计覆盖 |
| --- | ---: | ---: | ---: | ---: |
| 本机联调 | 1 | 360 秒 | 5 | 396 秒 |
| 连续三轮生成干扰对照 | 3 | 1080 秒（18 分钟） | 15 | 1146 秒 |

第一条样片立即派发，之后每隔 `I` 秒派发一条。设每条固定等待 `D` 秒，`N` 条样片预计覆盖 `D + (N - 1) × I` 秒。若需覆盖 `W` 秒（含余量），至少准备 `1 + ceil(max(0, W - D) / I)` 条，单批上限 24 条。间隔须小于每条的等待时间，并留足并发名额。实际执行还受请求耗时、排队和音频提取影响，以 `check_window.py` 核对结果为准。

```bash
set -e
: "${PERF_TEST_PASSWORD:?需要隔离测试口令}"
export PERF_TEST_PASSWORD
export PERF_MOCK_GENERATION=1 PERF_MOCK_PROCESSOR=mock_generation:build_processor
export PERF_MOCK_DELAY_SECONDS=96 PERF_MOCK_MAX_CONCURRENCY=2
export WEB_CONCURRENCY=1
rounds=1
count=5
interval=75
dc=(docker compose -p course-video-perf -f deploy/perf/compose.perf.yaml --env-file deploy/perf/.env.perf)
out=data/local/perf-issue-33
mkdir -p "$out"
"${dc[@]}" up -d --wait --no-deps --force-recreate backend
"${dc[@]}" exec -T -e PERF_TEST_PASSWORD backend python /app/perf_mock/generation_load.py \
  prepare --count "$count" --seconds 3600 > "$out/prepared.json"
course=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["course_id"])' "$out/prepared.json")
```

准备阶段生成一份与 M-03 媒体规格相同的纯色静音 H.264/AAC 视频，经教师上传接口创建 `count` 条独立记录，并分别设置测试授权。使用默认测试库 `course_perf`、默认 Cookie 和 `perf_teacher_01`。生成用的课程名以 `PERF33-生成干扰-` 开头。每次重测都要在计时前准备新草稿。派发前驱动逐条查询生成状态，只有整批视频均为草稿且 `generation` 为 `null` 才开始派发。失败过的视频即使仍是草稿，也不能复用。

## 同步启动

在同一 Bash 会话中执行。每次使用新目录，避免误读上轮的启动信号。等本轮首个 `perf33 submitted` 出现后再缓冲 2 秒，随后启动检索。该信号仅表示任务已受理，实际开始时间以执行日志为准。远端联调时先校准两端时钟并记录网络拓扑，由服务端通知客户端首个任务已受理，客户端使用相同清单和负载开始预检。

```bash
trial=$(mktemp -d "$out/generation.XXXXXXXX")
echo "本轮输出目录 $trial"
"${dc[@]}" exec -T -e PERF_TEST_PASSWORD backend python /app/perf_mock/generation_load.py \
  run "$course" --interval "$interval" > "$trial/generation.json" 2> "$trial/driver.log" &
driver=$!
deadline=$((SECONDS + 90))
until grep -q '^perf33 submitted ' "$trial/driver.log" 2>/dev/null; do
  if ! kill -0 "$driver" 2>/dev/null || (( SECONDS >= deadline )); then
    echo "未收到首个任务的受理信号，取消检索。请检查 $trial/driver.log 和后台任务状态。" >&2
    exit 1
  fi
  sleep 1
done
sleep 2
python backend/tests/perf_subtitle_search_runner.py run \
  --base-url http://127.0.0.1:18083 --manifest "$out/manifest.json" \
  --vus 20 --rounds "$rounds" --warmup-seconds 60 --duration-seconds 300 \
  --topology 'local Docker -> web -> backend -> PostgreSQL' --output-dir "$trial/active"
wait "$driver"
"${dc[@]}" logs --no-color --no-log-prefix backend | grep 'perf33 task=' > "$trial/slots.log"
python deploy/perf/mock/check_window.py "$trial/generation.json" "$trial/active/summary.json" "$trial/slots.log"
"${dc[@]}" exec -T backend python /app/backend/perf_subtitle_search_seed.py \
  --allow-non-loopback --export-manifest-only > "$trial/manifest-after.json"
```

## 核对结果

- `generation.json` 记录任务受理至回报耗时。每个任务必须成功进入待审核，且所有字幕和章节均待确认。按 10 秒一条字幕、30 条一章，3600 秒视频应有 360 条字幕和 12 章。
- `slots.log` 记录获得执行名额后的起止时间。清单条数、声明数量和唯一任务数必须相同，所有任务均须成功。日志中无关任务和无效编号会被忽略，每个本轮任务仍须恰好匹配一条执行记录。检索窗口和执行区间的时间戳须带时区。
- 客户端运行期（含预检、预热、计时和收尾）必须连续覆盖，且并发不超限。缺日志、超限或有空档均返回非零退出码。若有空档，按出现位置调整启动时间、派发间隔或样片数量后重测。保留原轮次的输出。
- 对比前后清单中的 `target_course`、`students` 和 `queries`。目标课应仍有 16 个已发布视频、10,000 条已确认字幕，10 词预期命中数和首页内容一致。生成课新增的待审核字幕只增加全库总数。
- 报告分别列出空闲和生成期的 P95、最大耗时、错误率与任务实测耗时。单机的一轮对照只能用于联调，#33 正式验收另按 SRS §5.1 的环境和三轮要求执行。

## 模拟范围

`mock_generation.py` 复用真实派发、授权复核、FFmpeg 音频提取、结果校验及落库。以本地生成的转写、校正和分章结果代替百炼与学校模型的响应。固定等待按 60%、20%、20% 分摊，分批校正只等待一次。默认等待 30 秒（可设 0–600），每进程默认同时处理 1 个任务（可设 1–4）。此配置模拟等待期间的资源占用，不能用于估算真实模型的速度或转写准确率。

在 `backend` 下执行 `python -m pytest -q tests/test_perf_mock_generation.py`。完整回归需要 FFmpeg 和 FFprobe。样片、口令、数据库及原始压测数据留在本地。
