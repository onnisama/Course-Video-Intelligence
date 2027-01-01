<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  ApiError,
  type CourseFeedbackItem,
  type CourseVideo,
  type FeedbackStatusFilter,
  type FeedbackTargetType,
  handleCourseFeedback,
  listCourseFeedback,
} from '../api'
import {
  defaultFeedbackPendingStore,
  type FeedbackErrorContext,
  feedbackStatusLabel,
  feedbackTargetTypeLabel,
  useCourseFeedbackManager,
} from '../courseFeedback'

const props = defineProps<{
  courseId: string
  videos?: readonly CourseVideo[]
  roleJustChecked?: boolean
}>()

const emit = defineEmits<{
  sessionExpired: []
  accessDenied: []
  review: [video: CourseVideo, focus?: { targetType: FeedbackTargetType; targetId: string }]
}>()

const dateFormatter = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
let loadGeneration = 0
let initialLoadCompletedGeneration = 0
const knownVideos = ref<Map<string, CourseVideo>>(new Map())

function syncKnownVideos(videos: readonly CourseVideo[] | undefined): void {
  if (!videos || videos.length === 0) return
  const next = new Map(knownVideos.value)
  for (const video of videos) {
    if (video.courseId === props.courseId) next.set(video.id, video)
  }
  knownVideos.value = next
}

function formatError(failure: unknown, context: FeedbackErrorContext): string {
  if (!(failure instanceof ApiError)) {
    if (context === 'postWriteRefresh') return '操作已保存，但刷新列表失败，请点击重新刷新。'
    if (context === 'refresh') return '反馈列表刷新失败，请检查网络后重试。'
    return '暂时无法连接后端服务，请检查网络后重试。'
  }
  if (failure.code === 'ORIGIN_FORBIDDEN') return '请求来源校验失败，请重新打开页面后重试。'
  if (failure.code === 'AUTH_REQUIRED' || failure.status === 401) return '登录会话已失效，请重新登录。'
  if (failure.code === 'FORBIDDEN' || failure.status === 403) return '当前账号没有查看或处理本课错误反馈的权限。'
  if (failure.code === 'FEEDBACK_NOT_FOUND' || failure.status === 404) {
    return '该条反馈已不存在或不属于本课程，已从当前列表移除。'
  }
  if (failure.code === 'INVALID_REQUEST' || failure.status === 422) {
    return context === 'handle' ? '处理参数不合法，请刷新后重试。' : '筛选或分页参数不合法，请重置后重试。'
  }
  if (failure.code === 'COURSE_UNAVAILABLE' || failure.status === 503) {
    if (context === 'postWriteRefresh') return '操作已保存，但反馈列表暂时无法刷新，请点击重新刷新。'
    if (context === 'refresh') return '反馈列表刷新失败，请稍后重试。'
    return '反馈服务暂不可用，请稍后重试。'
  }
  if (context === 'postWriteRefresh') return '操作已保存，但刷新列表失败，请重试。'
  if (context === 'refresh') return '反馈列表刷新失败，请稍后重试。'
  return '操作失败，请稍后重试。'
}

const {
  items,
  page,
  total,
  totalPages,
  pendingTotal,
  pendingTotalStale,
  statusFilter,
  targetTypeFilter,
  videoIdFilter,
  hasActiveFilters,
  isTrulyEmpty,
  needsSyncAfterEmptiedPage,
  lastRefreshReason,
  loading,
  refreshing,
  hasLoaded,
  accessDenied,
  loadError,
  refreshError,
  actionError,
  notice,
  loadCourse,
  reset,
  refresh,
  retryRefresh,
  setStatusFilter,
  setTargetTypeFilter,
  setVideoIdFilter,
  resetFilters,
  goToPage,
  markHandled,
  isFeedbackPending,
} = useCourseFeedbackManager({
  listFeedback: listCourseFeedback,
  handleFeedback: handleCourseFeedback,
  formatError,
  isUnauthorized: (failure) => failure instanceof ApiError && failure.status === 401,
  isForbidden: (failure) =>
    failure instanceof ApiError && failure.status === 403 && failure.code !== 'ORIGIN_FORBIDDEN',
  isFeedbackNotFound: (failure) =>
    failure instanceof ApiError && (failure.code === 'FEEDBACK_NOT_FOUND' || failure.status === 404),
  onSessionExpired: () => emit('sessionExpired'),
  onAccessDenied: () => {
    const isInitialSuppressed = Boolean(props.roleJustChecked) && initialLoadCompletedGeneration !== loadGeneration
    if (!isInitialSuppressed) emit('accessDenied')
  },
  pendingStore: defaultFeedbackPendingStore,
})

const videoOptions = computed(() => {
  const seen = new Map<string, string>()
  for (const video of knownVideos.value.values()) seen.set(video.id, video.title)
  for (const video of props.videos ?? []) {
    if (video.courseId === props.courseId) seen.set(video.id, video.title)
  }
  for (const item of items.value) {
    if (!seen.has(item.videoId)) seen.set(item.videoId, item.videoTitle)
  }
  return [...seen.entries()].map(([id, title]) => ({ id, title }))
})

function reviewableVideo(item: CourseFeedbackItem): CourseVideo {
  const cached = knownVideos.value.get(item.videoId)
  if (cached && cached.status !== 'draft') {
    return cached
  }
  // 反馈仅能在已发布内容上产生；若视频列表未就绪、刷新失败或缓存仍停留在旧 draft 快照，
  // 直接使用反馈记录自带的视频标识进入审核页，最终可审状态由服务端 GET /review 权威判定。
  return {
    id: item.videoId,
    courseId: props.courseId,
    title: item.videoTitle,
    originalFilename: '',
    uploadedAt: item.submittedAt,
    status: 'published',
  }
}

function formatDate(value: string | null): string {
  if (!value) return '—'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? '—' : dateFormatter.format(parsed)
}

function onStatusChange(event: Event): void {
  const value = (event.target as HTMLSelectElement).value as FeedbackStatusFilter
  void setStatusFilter(value)
}

function onTargetTypeChange(event: Event): void {
  const value = (event.target as HTMLSelectElement).value as FeedbackTargetType | ''
  void setTargetTypeFilter(value)
}

function onVideoChange(event: Event): void {
  const value = (event.target as HTMLSelectElement).value
  void setVideoIdFilter(value)
}

function openVideoReview(item: CourseFeedbackItem): void {
  const video = reviewableVideo(item)
  if (video) emit('review', video, { targetType: item.targetType, targetId: item.targetId })
}

function startCourseLoad(courseId: string): void {
  const gen = ++loadGeneration
  void loadCourse(courseId).finally(() => {
    if (gen === loadGeneration) initialLoadCompletedGeneration = gen
  })
}

watch(() => props.videos, (videos) => {
  syncKnownVideos(videos)
}, { immediate: true })

watch(() => props.courseId, (courseId) => {
  knownVideos.value = new Map()
  syncKnownVideos(props.videos)
  if (!courseId.trim()) {
    loadGeneration += 1
    reset()
    return
  }
  startCourseLoad(courseId)
})

onMounted(() => {
  syncKnownVideos(props.videos)
  if (props.courseId.trim()) startCourseLoad(props.courseId)
})

onBeforeUnmount(() => {
  loadGeneration += 1
  reset()
})

defineExpose({ pendingTotal, pendingTotalStale, loading, refreshing, refresh })
</script>

<template>
  <section
    class="feedback-panel"
    aria-labelledby="course-feedback-title"
    :aria-busy="loading || refreshing"
  >
    <header class="feedback-head">
      <div>
        <h2 id="course-feedback-title">错误反馈</h2>
        <p>查看学生针对已发布字幕片段或章节提交的错误说明，核对后标记为已处理。</p>
      </div>
      <div class="head-meta">
        <span
          v-if="pendingTotalStale"
          class="badge"
          data-status="pending"
        >
          待处理数待同步
        </span>
        <span
          v-else-if="pendingTotal !== null"
          class="badge"
          :data-status="pendingTotal > 0 ? 'pending' : 'handled'"
        >
          待处理 {{ pendingTotal }} 条
        </span>
      </div>
    </header>

    <div class="filters" role="search" aria-label="筛选错误反馈">
      <div class="field">
        <label for="feedback-filter-status">处理状态</label>
        <select
          id="feedback-filter-status"
          :value="statusFilter"
          :disabled="loading || accessDenied"
          @change="onStatusChange"
        >
          <option value="pending">未处理</option>
          <option value="handled">已处理</option>
          <option value="all">全部状态</option>
        </select>
      </div>
      <div class="field">
        <label for="feedback-filter-type">内容类型</label>
        <select
          id="feedback-filter-type"
          :value="targetTypeFilter"
          :disabled="loading || accessDenied"
          @change="onTargetTypeChange"
        >
          <option value="">全部类型</option>
          <option value="subtitle_segment">字幕片段</option>
          <option value="chapter">章节</option>
        </select>
      </div>
      <div class="field">
        <label for="feedback-filter-video">所属视频</label>
        <select
          id="feedback-filter-video"
          :value="videoIdFilter"
          :disabled="loading || accessDenied"
          @change="onVideoChange"
        >
          <option value="">全部视频</option>
          <option v-for="video in videoOptions" :key="video.id" :value="video.id">
            {{ video.title }}
          </option>
        </select>
      </div>
    </div>

    <div v-if="actionError || refreshError" class="message-stack">
      <p v-if="actionError" class="error" role="alert">{{ actionError }}</p>
      <div v-if="refreshError" class="error error-refresh" role="alert">
        <p>{{ refreshError }}</p>
        <button
          class="secondary"
          type="button"
          :disabled="refreshing || loading"
          @click="retryRefresh"
        >
          {{ refreshing ? '正在刷新…' : '重新刷新' }}
        </button>
      </div>
    </div>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>

    <p v-if="loading" class="state" role="status">正在加载错误反馈…</p>

    <div v-else-if="loadError" class="error error-refresh" role="alert">
      <p>{{ loadError }}</p>
      <button
        v-if="!accessDenied"
        class="secondary"
        type="button"
        :disabled="loading || refreshing"
        @click="refresh"
      >
        {{ loading || refreshing ? '正在加载…' : '重试' }}
      </button>
    </div>

    <template v-else-if="hasLoaded">
      <div v-if="needsSyncAfterEmptiedPage" class="empty-state" role="status">
        <p>
          {{
            total > 0
              ? `当前页记录已更新，仍有 ${total} 条匹配反馈待同步，请点击「重新刷新」查看。`
              : lastRefreshReason === 'manual'
                ? '列表尚未完成同步，请点击「重新刷新」获取最新反馈状态。'
                : '当前页记录已更新，列表尚未完成同步，请点击「重新刷新」确认最新状态。'
          }}
        </p>
        <button
          class="secondary"
          type="button"
          :disabled="loading || refreshing"
          @click="retryRefresh"
        >
          {{ refreshing ? '正在刷新…' : '重新刷新' }}
        </button>
      </div>

      <div v-else-if="isTrulyEmpty" class="empty-state" role="status">
        <p>
          {{ hasActiveFilters ? '当前筛选条件下暂无错误反馈。' : '当前没有未处理的错误反馈。' }}
        </p>
        <button
          v-if="hasActiveFilters"
          class="secondary"
          type="button"
          :disabled="loading || refreshing"
          @click="resetFilters"
        >
          重置筛选
        </button>
      </div>

      <template v-else>
        <div class="table-wrap">
          <table>
            <caption class="visually-hidden">课程错误反馈列表</caption>
            <thead>
              <tr>
                <th id="fb-col-status" scope="col">状态</th>
                <th id="fb-col-target" scope="col">视频与目标内容</th>
                <th id="fb-col-content" scope="col">反馈说明</th>
                <th id="fb-col-submit" scope="col">提交信息</th>
                <th id="fb-col-handle" scope="col">处理信息</th>
                <th id="fb-col-actions" scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="item in items"
                :key="item.feedbackId"
                :data-feedback-id="item.feedbackId"
                :data-target-id="item.targetId"
              >
                <td class="col-status" headers="fb-col-status">
                  <span class="cell-label">状态</span>
                  <span class="badge" :data-status="item.status">{{ feedbackStatusLabel(item.status) }}</span>
                </td>
                <td class="col-target" headers="fb-col-target">
                  <span class="cell-label">视频与目标内容</span>
                  <div class="target-video">
                    <strong class="video-title">{{ item.videoTitle }}</strong>
                    <button
                      type="button"
                      class="link"
                      @click="openVideoReview(item)"
                    >
                      去审核
                    </button>
                  </div>
                  <div class="target-meta">
                    <span class="badge">{{ feedbackTargetTypeLabel(item.targetType) }}</span>
                    <span class="excerpt" :title="item.targetExcerpt">{{ item.targetExcerpt }}</span>
                  </div>
                </td>
                <td class="col-content" headers="fb-col-content">
                  <span class="cell-label">反馈说明</span>
                  <p class="content-text">{{ item.content }}</p>
                </td>
                <td class="col-submit" headers="fb-col-submit">
                  <span class="cell-label">提交信息</span>
                  <div class="actor">{{ item.submittedBy }}</div>
                  <time :datetime="item.submittedAt">{{ formatDate(item.submittedAt) }}</time>
                </td>
                <td class="col-handle" headers="fb-col-handle">
                  <span class="cell-label">处理信息</span>
                  <template v-if="item.status === 'handled'">
                    <div class="actor">{{ item.handledBy }}</div>
                    <time v-if="item.handledAt" :datetime="item.handledAt">{{ formatDate(item.handledAt) }}</time>
                  </template>
                  <span v-else class="muted-copy">待处理</span>
                </td>
                <td class="col-actions" headers="fb-col-actions">
                  <span class="cell-label">操作</span>
                  <button
                    v-if="item.status === 'pending'"
                    class="secondary"
                    type="button"
                    :disabled="loading || isFeedbackPending(item.feedbackId)"
                    @click="markHandled(item)"
                  >
                    {{ isFeedbackPending(item.feedbackId) ? '处理中…' : '标记为已处理' }}
                  </button>
                  <span v-else class="muted-copy">已处理</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <nav v-if="totalPages > 1 || page > 1" class="pagination" aria-label="反馈分页">
          <span class="page-summary">第 {{ Math.min(page, totalPages) }} / {{ totalPages }} 页 · 共 {{ total }} 条</span>
          <div class="page-actions">
            <button
              class="secondary"
              type="button"
              :disabled="loading || refreshing || page <= 1"
              @click="goToPage(page - 1)"
            >
              上一页
            </button>
            <button
              class="secondary"
              type="button"
              :disabled="loading || refreshing || page >= totalPages"
              @click="goToPage(page + 1)"
            >
              下一页
            </button>
          </div>
        </nav>
      </template>
    </template>
  </section>
</template>

<style scoped>
.feedback-panel {
  border-radius: var(--radius-lg);
  background: var(--paper);
  box-shadow: var(--shadow-card);
  padding: var(--s6);
}

.feedback-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--s4);
  margin-block-end: var(--s5);
}

.feedback-head h2 {
  margin: 0;
  font-size: var(--text-xl);
  line-height: 1.2;
  letter-spacing: -.02em;
}

.feedback-head p {
  margin: var(--s2) 0 0;
  max-width: 64ch;
  color: var(--muted);
  font-size: var(--text-sm);
}

.head-meta {
  display: flex;
  align-items: center;
  gap: var(--s2);
  flex: none;
}

.filters {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--s4);
  margin-block-end: var(--s5);
}

.message-stack {
  display: grid;
  gap: var(--s2);
  margin-block-end: var(--s4);
}

.message-stack .error {
  margin: 0;
}

.error-refresh {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--s2) var(--s4);
}

.error-refresh p {
  margin: 0;
  flex: 1 1 16rem;
}

.notice {
  margin: 0 0 var(--s4);
  padding: var(--s3) var(--s4);
  border-radius: var(--radius);
  background: var(--success-soft);
  color: var(--success);
  font-size: var(--text-sm);
}

.state,
.empty-state {
  padding: var(--s6) var(--s4);
  border: var(--border);
  border-radius: var(--radius);
  background: var(--paper);
  color: var(--muted);
  font-size: var(--text-sm);
  text-align: center;
}

.empty-state {
  display: grid;
  justify-items: center;
  gap: var(--s3);
}

.table-wrap {
  border: var(--border);
  border-radius: var(--radius);
  background: var(--paper);
}

table {
  width: 100%;
  border-spacing: 0;
  font-size: var(--text-sm);
}

th,
td {
  padding: var(--s3) var(--s4);
  border-block-end: var(--border);
  text-align: start;
  vertical-align: top;
}

th {
  background: var(--surface);
  color: var(--muted);
  font-size: var(--text-xs);
  font-weight: 700;
  white-space: nowrap;
}

th:first-child { border-top-left-radius: var(--radius); }
th:last-child { border-top-right-radius: var(--radius); }
tbody tr:last-child td { border-block-end: 0; }

.cell-label {
  display: none;
}

.col-status,
.col-actions {
  white-space: nowrap;
}

.target-video {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--s1) var(--s3);
}

.video-title {
  overflow-wrap: anywhere;
}

.target-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--s2);
  margin-block-start: var(--s2);
}

.excerpt {
  color: var(--muted);
  font-size: var(--text-xs);
  overflow-wrap: anywhere;
}

.content-text {
  margin: 0;
  max-width: 34ch;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.actor {
  font-weight: 600;
  overflow-wrap: anywhere;
}

td time {
  display: block;
  margin-block-start: var(--s1);
  color: var(--muted);
  font-size: var(--text-xs);
}

.muted-copy {
  color: var(--muted);
  font-size: var(--text-xs);
}

.pagination {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--s3);
  margin-block-start: var(--s4);
}

.page-summary {
  color: var(--muted);
  font-size: var(--text-sm);
}

.page-actions {
  display: flex;
  gap: var(--s2);
}

.visually-hidden {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

@media (max-width: 54rem) {
  .feedback-panel { padding: var(--s4); }
  .feedback-head { flex-direction: column; gap: var(--s2); }
  .filters { grid-template-columns: minmax(0, 1fr); gap: var(--s3); }
  .table-wrap { border-inline: 0; border-radius: 0; }
  table, tbody { display: block; }
  thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  tbody tr {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: var(--s3);
    padding-block: var(--s4);
  }
  tbody tr + tr { border-block-start: var(--border); }
  td { border: 0; padding: 0; }
  .cell-label {
    display: block;
    margin-block-end: var(--s1);
    color: var(--muted);
    font-size: var(--text-xs);
    font-weight: 600;
  }
  .content-text { max-width: none; }
  .col-actions { white-space: normal; }
}
</style>
