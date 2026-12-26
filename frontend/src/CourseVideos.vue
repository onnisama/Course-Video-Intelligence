<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  ApiError, listUploadedVideos, uploadCourseVideo, type CourseVideo, type VideoStatus,
} from './api'
import { createVideoUploader } from './videoUpload'
import VideoGenerationActions from './components/VideoGenerationActions.vue'

const props = defineProps<{ userId: string; courseId: string; canUpload: boolean; roleJustChecked?: boolean }>()
const emit = defineEmits<{ sessionExpired: []; accessDenied: []; review: [video: CourseVideo]; closeUpload: [] }>()
const uploadOpen = defineModel<boolean>('uploadOpen', { required: true })

const STATUS_LABELS: Record<VideoStatus, string> = {
  draft: '草稿',
  pending_review: '待审核',
  published: '已发布',
}
const uploadTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const uploadDate = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' })
const requests = new AbortController()
const uploadVideo = createVideoUploader(uploadCourseVideo)
const videos = ref<CourseVideo[]>([])
const loading = ref(true)
const listError = ref('')
const accessDenied = ref(false)
const title = ref('')
const selectedFile = ref<File | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const uploading = ref(false)
const uploadError = ref('')
const uploadSuccess = ref('')
const detailsId = ref<string>()
const generationId = ref<string>()
const count = computed(() => listError.value || (loading.value && !videos.value.length) ? null : videos.value.length)
const uploadNotice = computed(() => uploading.value ? '视频正在上传…' : uploadError.value || uploadSuccess.value)
let listRequest = 0

async function toggleGeneration(id: string) {
  generationId.value = generationId.value === id ? undefined : id
  await nextTick()
  document.getElementById(generationId.value ? 'generation-panel' : 'generate-' + id)?.focus()
}

function generated(event: { courseId: string; videoId: string }) {
  if (event.courseId === props.courseId && event.videoId === generationId.value) void refreshVideos()
}

function handleAccessDenied(): void {
  generationId.value = undefined
  emit('accessDenied')
}

async function refreshVideos(): Promise<void> {
  const revision = ++listRequest
  loading.value = true
  listError.value = ''
  try {
    const result = await listUploadedVideos(props.courseId, requests.signal)
    if (requests.signal.aborted || revision !== listRequest) return
    videos.value = result
    if (!result.some(video => video.id === generationId.value)) generationId.value = undefined
    if (!result.some(video => video.id === detailsId.value)) detailsId.value = undefined
    accessDenied.value = false
  } catch (failure) {
    if (requests.signal.aborted || revision !== listRequest) return
    videos.value = []
    generationId.value = detailsId.value = undefined
    if (failure instanceof ApiError && failure.status === 401) {
      emit('sessionExpired')
      return
    }
    accessDenied.value = failure instanceof ApiError && failure.status === 403
    // 撤权后返回列表前已复核会话与课程。首查仍被拒时显示错误，不再次自动验证。
    if (accessDenied.value && !(revision === 1 && props.roleJustChecked)) handleAccessDenied()
    listError.value = accessDenied.value
      ? '当前账号没有查看本课视频的权限。'
      : '暂时无法加载视频列表，请重试。'
  } finally {
    if (revision === listRequest) loading.value = false
  }
}

function selectFile(event: Event): void {
  const input = event.target as HTMLInputElement
  selectedFile.value = input.files?.[0] ?? null
  uploadError.value = ''
  uploadSuccess.value = ''
}

function describeUploadError(failure: unknown): string {
  if (!(failure instanceof ApiError)) return '上传结果未确认，请用相同文件和视频名称重试。'

  switch (failure.status) {
    case 403:
      return failure.detail.code === 'ORIGIN_FORBIDDEN'
        ? '上传来源校验失败，请重新打开课程页面。'
        : '当前账号没有上传本课视频的权限。'
    case 413: {
      const limit = failure.detail.max_size_bytes
      if (typeof limit === 'number' && Number.isSafeInteger(limit) && limit > 0) {
        return `文件超过单文件上限（${limit.toLocaleString('zh-CN')} 字节）。`
      }
      return '文件超过单文件大小上限。'
    }
    case 415: {
      const formats = failure.detail.supported_formats
      if (Array.isArray(formats) && formats.length && formats.every(format => typeof format === 'string')) {
        return `请选用支持的格式（${formats.join('、')}）。`
      }
      return '文件格式不受支持。'
    }
    case 422:
      return '请选择有效的非空视频文件。'
    default:
      return '上传失败，请稍后重试。'
  }
}

function warnBeforeUnload(event: BeforeUnloadEvent) {
  event.preventDefault()
  event.returnValue = true
}

function focusUpload() {
  if (uploading.value) document.getElementById('course-upload')?.focus()
  else fileInput.value?.focus()
}

async function submitUpload(): Promise<void> {
  const file = selectedFile.value
  if (!props.canUpload || accessDenied.value || loading.value || uploading.value || !file) return

  uploading.value = true
  window.addEventListener('beforeunload', warnBeforeUnload)
  uploadError.value = ''
  uploadSuccess.value = ''
  try {
    const record = await uploadVideo(props.userId, props.courseId, file, title.value, requests.signal)
    if (requests.signal.aborted) return
    uploadSuccess.value = `已上传「${record.title}」。`
    title.value = ''
    selectedFile.value = null
    if (fileInput.value) fileInput.value.value = ''
    uploadOpen.value = false
    await refreshVideos()
  } catch (failure) {
    if (requests.signal.aborted) return
    if (failure instanceof ApiError && failure.status === 401) {
      emit('sessionExpired')
      return
    }
    uploadError.value = describeUploadError(failure)
    if (failure instanceof ApiError && failure.status === 403 && failure.detail.code === 'FORBIDDEN') {
      handleAccessDenied()
      await refreshVideos()
    }
  } finally {
    window.removeEventListener('beforeunload', warnBeforeUnload)
    uploading.value = false
  }
}

onMounted(refreshVideos)
onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', warnBeforeUnload)
  requests.abort()
})

defineExpose({ count, loading, refreshVideos, uploading, accessDenied, uploadNotice, focusUpload })
</script>

<template>
  <div class="course-videos">
    <form v-if="canUpload && !accessDenied" v-show="uploadOpen" id="course-upload" class="video-upload"
          tabindex="-1" aria-labelledby="upload-heading" :aria-busy="uploading"
          @submit.prevent="submitUpload" @keydown.esc="emit('closeUpload')">
      <header>
        <h2 id="upload-heading">上传视频</h2>
        <span id="video-format" class="hint">MP4（H.264 视频、AAC 音频）</span>
      </header>
      <div class="upload-fields">
        <div class="field">
          <label for="video-file">视频文件</label>
          <input id="video-file" ref="fileInput" type="file" accept=".mp4,video/mp4"
                 aria-describedby="video-format" required :disabled="uploading" @change="selectFile">
        </div>
        <div class="field">
          <label for="video-title">视频名称（可选）</label>
          <input id="video-title" v-model="title" type="text" :disabled="uploading" placeholder="默认使用原文件名">
        </div>
        <button class="primary" type="submit" :disabled="!selectedFile || loading || uploading">
          {{ uploading ? '正在上传…' : '上传' }}
        </button>
      </div>
    </form>
    <p v-if="uploadError" class="error" role="alert">{{ uploadError }}</p>
    <p v-else-if="uploadSuccess" class="feedback-success" role="status">{{ uploadSuccess }}</p>

    <section class="video-list" aria-label="已上传视频" :aria-busy="loading">
      <p v-if="listError" class="error" role="alert">{{ listError }}</p>
      <p v-else-if="loading && !videos.length" class="state" role="status">正在加载视频…</p>
      <div v-else-if="!videos.length" class="empty">
        <svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"
             stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <rect x="2" y="4" width="20" height="16" rx="3"/><path d="M10 9v6l5-3z"/>
        </svg>
        <h2>本课暂无上传记录</h2>
        <p v-if="canUpload && !uploadOpen">点击「上传视频」，添加本课的第一条视频。</p>
      </div>
      <div v-else class="video-table-wrap">
        <table class="video-table" aria-label="已上传视频">
          <thead>
            <tr>
              <th scope="col">视频名称</th>
              <th scope="col" class="date">上传日期</th>
              <th scope="col" class="status">发布状态</th>
              <th scope="col" class="actions">操作</th>
            </tr>
          </thead>
          <tbody v-for="video in videos" :key="video.id">
            <tr class="video-row">
              <th scope="row" class="name">
                <div class="video-title">
                  <span class="video-icon" aria-hidden="true">
                    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                         stroke-linejoin="round" stroke-width="1.7">
                      <rect x="2" y="4" width="20" height="16" rx="3"/>
                      <path d="M10 8.5v7l5.5-3.5z" fill="currentColor" stroke-width="1"/>
                    </svg>
                  </span>
                  <span class="title-text">{{ video.title }}</span>
                </div>
              </th>
              <td class="date"><time :datetime="video.uploadedAt">{{ uploadDate.format(new Date(video.uploadedAt)) }}</time></td>
              <td class="status"><span class="badge" :data-status="video.status">{{ STATUS_LABELS[video.status] }}</span></td>
              <td class="actions">
                <div class="video-actions">
                  <button v-if="video.status !== 'draft'" class="link" type="button" :disabled="uploading"
                          :aria-label="`校对字幕：${video.title}`" @click="emit('review', video)">校对字幕</button>
                  <button v-if="canUpload" :id="'generate-' + video.id" type="button" class="link"
                          :class="{ subtle: video.status !== 'draft' }" :aria-label="`授权与生成：${video.title}`"
                          :aria-expanded="generationId === video.id" @click="toggleGeneration(video.id)">授权与生成</button>
                  <span v-else-if="video.status === 'draft'" class="hint">尚不可审核</span>
                  <button class="link more" type="button" :aria-label="`视频详情：${video.title}`"
                          :aria-expanded="detailsId === video.id"
                          @click="detailsId = detailsId === video.id ? undefined : video.id">
                    详情
                    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor"
                         stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                      <path d="m4 6 4 4 4-4"/>
                    </svg>
                  </button>
                </div>
              </td>
            </tr>
            <tr v-if="detailsId === video.id" class="expanded">
              <td colspan="4">
                <dl>
                  <dt>视频名称</dt><dd>{{ video.title }}</dd>
                  <dt>原文件名</dt><dd>{{ video.originalFilename }}</dd>
                  <dt>上传时间</dt><dd><time :datetime="video.uploadedAt">{{ uploadTime.format(new Date(video.uploadedAt)) }}</time></dd>
                </dl>
              </td>
            </tr>
            <tr v-if="canUpload && generationId === video.id" class="expanded">
              <td colspan="4">
                <div id="generation-panel" tabindex="-1">
                  <VideoGenerationActions :video="video" @generated="generated" @close="toggleGeneration(video.id)"
                    @session-expired="emit('sessionExpired')" @access-denied="handleAccessDenied" />
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>

<style scoped>
.course-videos { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--s4); }
.video-upload, .empty, .video-table-wrap {
  border: var(--border);
  border-radius: var(--radius-lg);
  background: var(--paper);
  box-shadow: var(--shadow);
}
.video-upload { padding: var(--s5) var(--s6); }
.video-upload header { display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--s2) var(--s4); }
.video-upload h2, .empty h2 { font-size: var(--text-lg); }
.upload-fields {
  display: grid;
  grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr) auto;
  align-items: end;
  gap: var(--s4);
  margin-top: var(--s4);
}
.upload-fields input { height: var(--control-height); font-size: var(--text-sm); }
.upload-fields input[type='file'] { overflow: hidden; padding: var(--s1); }
.upload-fields input::file-selector-button {
  padding: 0 var(--s3);
  margin-right: var(--s3);
  height: 100%;
  border: none;
  border-radius: var(--radius-sm);
  color: var(--accent);
  background: var(--accent-soft);
  font-weight: 600;
  cursor: pointer;
}
.feedback-success, .course-videos .error { margin: 0; overflow-wrap: anywhere; }
.feedback-success {
  border-radius: var(--radius);
  padding: var(--s3);
  background: var(--success-soft);
  color: var(--success);
  font-size: var(--text-sm);
}
.empty { text-align: center; padding: var(--s12) var(--s4); }
.empty svg { color: var(--accent); }
.empty h2 { margin: var(--s4) 0 var(--s2); color: var(--ink); }
.video-table {
  width: 100%;
  table-layout: fixed;
  border-spacing: 0;
  text-align: start;
  font-size: var(--text-sm);
}
.video-table th { text-align: start; }
.video-table thead th {
  padding: var(--s3) var(--s5);
  background: var(--surface);
  color: var(--muted);
  font-weight: 600;
  font-size: var(--text-xs);
}
.video-table thead th:first-child { border-top-left-radius: var(--radius-lg); }
.video-table thead th:last-child { border-top-right-radius: var(--radius-lg); text-align: right; }
.video-table .date { width: 16%; color: var(--muted); font-variant-numeric: tabular-nums; }
.video-table .status { width: 14%; }
.video-table .actions { width: 18rem; }
.video-row > * { border-top: var(--border); padding: var(--s3) var(--s5); }
.video-row:is(:hover, :focus-within) { background: var(--canvas); }
.video-title, .video-actions, .more { display: flex; align-items: center; }
.video-title { gap: var(--s3); font-weight: 600; font-size: var(--text-base); }
.video-icon {
  display: grid;
  place-items: center;
  flex: none;
  width: 36px;
  height: 36px;
  background: var(--accent-soft);
  color: var(--accent);
  border-radius: var(--radius);
}
.title-text {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  overflow-wrap: anywhere;
}
.badge { border-radius: var(--pill); padding-inline: var(--s3); }
.badge::before {
  content: '';
  display: inline-block;
  width: 6px;
  height: 6px;
  border-radius: var(--pill);
  background: currentColor;
  margin-right: 6px;
  vertical-align: .15em;
}
.video-actions { gap: var(--s5); justify-content: flex-end; flex-wrap: wrap; }
.video-actions button { min-height: 36px; white-space: nowrap; }
.subtle, .more { color: var(--muted); font-weight: 500; }
.more { gap: var(--s1); }
.video-actions button[aria-expanded="true"], .video-actions button:hover { color: var(--accent); }
.more[aria-expanded="true"] svg { transform: rotate(180deg); }
.expanded td { padding: 0 var(--s5) var(--s4); }
dl {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: var(--s2) var(--s4);
  margin: 0;
  padding: var(--s4);
  border-radius: var(--radius);
  background: var(--canvas);
}
dt { color: var(--muted); }
dd { margin: 0; overflow-wrap: anywhere; }
@media (max-width: 960px) {
  .video-table thead th, .video-row > * { padding-inline: var(--s3); }
  .video-actions { gap: var(--s3); }
  .video-table .actions { width: 15rem; }
}
@media (max-width: 800px) {
  .upload-fields { grid-template-columns: minmax(0, 1fr); }
  .video-upload { padding: var(--s4); }
  .video-table-wrap { border: 0; background: none; box-shadow: none; }
  .video-table { display: grid; gap: var(--s3); grid-template-columns: minmax(0, 1fr); }
  .video-table thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .video-table tbody {
    display: block;
    border: var(--border);
    border-radius: var(--radius);
    background: var(--paper);
    box-shadow: var(--shadow);
  }
  .video-row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    padding: var(--s4) var(--s4) var(--s1);
    gap: var(--s2);
  }
  .video-row > * { border: 0; padding: 0; }
  .video-row:is(:hover, :focus-within) { background: none; }
  .video-table .date, .video-table .status, .video-table .actions { width: auto; }
  .name, .video-table .actions { grid-column: 1 / -1; }
  .video-title { gap: var(--s2); }
  .video-icon { width: 32px; height: 32px; }
  .date { font-size: var(--text-xs); }
  .date::before { content: '上传于 '; }
  .video-actions { justify-content: flex-start; gap: 0 var(--s4); border-top: var(--border); }
  .video-actions button { min-height: var(--control-height); }
  .more { margin-left: auto; }
  .expanded, .expanded td { display: block; }
  .expanded td { padding-inline: var(--s3); }
  dl { gap: var(--s2); padding: var(--s3); }
}
</style>
