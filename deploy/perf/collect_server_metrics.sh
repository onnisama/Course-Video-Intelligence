#!/usr/bin/env bash
set -euo pipefail

# #33 课内字幕检索性能验收 —— 服务端只读环境、配置与执行计划采集脚本
# 仅执行只读命令，不修改数据库、容器或宿主机状态。

PROJECT_NAME="${PERF_PROJECT_NAME:-course-video-perf}"
COMPOSE_FILE="${PERF_COMPOSE_FILE:-deploy/perf/compose.perf.yaml}"
ENV_FILE="${PERF_ENV_FILE:-}"
COURSE_ID=""
PHASE="snapshot"

usage() {
    cat <<'EOF'
用法：
  bash deploy/perf/collect_server_metrics.sh [选项]

选项：
  --project NAME        Docker Compose 项目名（默认 course-video-perf）
  --compose PATH        Compose 文件路径（默认 deploy/perf/compose.perf.yaml）
  --env-file PATH       可选 .env 文件路径
  --phase LABEL         采集阶段标签（如 pre / during / post / smoke）
  --course-id UUID      若提供目标课程 ID，额外对 4 个代表性关键词执行 EXPLAIN (ANALYZE, BUFFERS)
  -h, --help            显示帮助
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --project) PROJECT_NAME="$2"; shift 2 ;;
        --compose) COMPOSE_FILE="$2"; shift 2 ;;
        --env-file) ENV_FILE="$2"; shift 2 ;;
        --phase) PHASE="$2"; shift 2 ;;
        --course-id) COURSE_ID="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "未知参数：$1" >&2; usage >&2; exit 2 ;;
    esac
done

COMPOSE_ARGS=(docker compose -p "$PROJECT_NAME" -f "$COMPOSE_FILE")
if [[ -n "$ENV_FILE" ]]; then
    COMPOSE_ARGS+=(--env-file "$ENV_FILE")
fi

section() {
    printf '\n==================== %s ====================\n' "$1"
}

section "METADATA"
printf 'phase: %s\n' "$PHASE"
printf 'utc_time: %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
printf 'local_time: %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')"
if command -v git >/dev/null 2>&1 && git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    printf 'git_commit: %s\n' "$(git rev-parse HEAD)"
    printf 'git_branch: %s\n' "$(git rev-parse --abbrev-ref HEAD)"
    printf 'git_dirty_count: %s\n' "$(git status --porcelain | wc -l | tr -d ' ')"
fi

section "HOST HARDWARE & OS"
if [[ -r /etc/os-release ]]; then
    grep -E '^(PRETTY_NAME|VERSION_ID)=' /etc/os-release || true
fi
uname -a || true
if command -v lscpu >/dev/null 2>&1; then
    lscpu | grep -E '^(Architecture|CPU\(s\)|Model name|Thread|Core|Socket)' || true
fi
if command -v free >/dev/null 2>&1; then
    free -h || true
fi
if command -v lsblk >/dev/null 2>&1; then
    lsblk -d -o NAME,ROTA,TRAN,SIZE,MODEL || true
fi
if command -v df >/dev/null 2>&1; then
    df -hT / /var/lib/docker 2>/dev/null || df -hT / || true
fi

section "HOST LOAD & DOCKER"
if command -v uptime >/dev/null 2>&1; then
    uptime || true
fi
docker version --format 'docker_client={{.Client.Version}} docker_server={{.Server.Version}}' || true
docker compose version || true
"${COMPOSE_ARGS[@]}" ps || true
docker stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.MemPerc}}\t{{.NetIO}}\t{{.BlockIO}}\t{{.PIDs}}' || true

section "BACKEND RUNTIME & DEPENDENCIES"
"${COMPOSE_ARGS[@]}" exec -T backend python -c "
import platform
from importlib import metadata
print('python:', platform.python_version())
for pkg in ('fastapi', 'uvicorn', 'SQLAlchemy', 'psycopg', 'alembic', 'pydantic', 'httpx'):
    try:
        print(f'{pkg}:', metadata.version(pkg))
    except metadata.PackageNotFoundError:
        print(f'{pkg}: <not installed>')
" || true
"${COMPOSE_ARGS[@]}" exec -T backend python -m alembic current --check-heads || true

section "POSTGRESQL CONFIG, INDEXES & ACTIVITY"
"${COMPOSE_ARGS[@]}" exec -T db sh -ec 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -X -v ON_ERROR_STOP=1' <<'SQL'
SHOW server_version;
SHOW shared_buffers;
SHOW effective_cache_size;
SHOW work_mem;
SHOW maintenance_work_mem;
SHOW max_connections;
SHOW random_page_cost;

SELECT 'courses' AS table_name, count(*) AS row_count FROM courses
UNION ALL SELECT 'users', count(*) FROM users
UNION ALL SELECT 'videos', count(*) FROM videos
UNION ALL SELECT 'subtitle_segments', count(*) FROM subtitle_segments
UNION ALL SELECT 'chapters', count(*) FROM chapters;

SELECT tablename, indexname, indexdef
FROM pg_indexes
WHERE schemaname = 'public'
  AND tablename IN ('videos', 'subtitle_segments', 'course_members', 'login_sessions')
ORDER BY tablename, indexname;

SELECT state, wait_event_type, wait_event, count(*) AS conn_count
FROM pg_stat_activity
WHERE datname = current_database()
GROUP BY state, wait_event_type, wait_event
ORDER BY conn_count DESC;
SQL

if [[ -n "$COURSE_ID" ]]; then
    if [[ ! "$COURSE_ID" =~ ^[0-9a-fA-F-]{36}$ ]]; then
        echo "非法 course-id：$COURSE_ID" >&2
        exit 2
    fi
    section "EXPLAIN (ANALYZE, BUFFERS) FOR REPRESENTATIVE QUERIES"
    # 与 backend/app/subtitle_search.py 的 search_subtitles SQL 保持一致
    for pattern in '%拉格朗日乘数法%' '%时间复杂度%' '%deepseek\_100\%%' '%量子纠缠不存在词%'; do
        printf '\n--- pattern: %s ---\n' "$pattern"
        "${COMPOSE_ARGS[@]}" exec -T db sh -ec 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -X -v ON_ERROR_STOP=1 -v cid="$1" -v pat="$2"' _ "$COURSE_ID" "$pattern" <<'SQL'
EXPLAIN (ANALYZE, BUFFERS)
WITH search_hits AS (
    SELECT videos.video_id,
           videos.title AS video_title,
           subtitle_segments.segment_id,
           subtitle_segments.text,
           subtitle_segments.start_seconds,
           subtitle_segments.sequence_no
    FROM subtitle_segments
    JOIN videos ON videos.video_id = subtitle_segments.video_id
    WHERE videos.course_id = :'cid'::uuid
      AND videos.video_status = 'published'
      AND subtitle_segments.confirmation = 'confirmed'
      AND subtitle_segments.text ILIKE :'pat' ESCAPE '\'
),
search_total AS (
    SELECT count(*) AS total FROM search_hits
),
search_page AS (
    SELECT search_hits.video_id,
           search_hits.video_title,
           search_hits.segment_id,
           search_hits.text,
           search_hits.start_seconds
    FROM search_hits
    ORDER BY search_hits.video_id ASC,
             search_hits.start_seconds ASC,
             search_hits.sequence_no ASC
    LIMIT 20 OFFSET 0
)
SELECT search_total.total,
       search_page.video_id,
       search_page.video_title,
       search_page.segment_id,
       search_page.text,
       search_page.start_seconds
FROM search_total
LEFT OUTER JOIN search_page ON true;
SQL
    done
fi
