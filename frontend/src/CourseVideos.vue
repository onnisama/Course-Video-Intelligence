<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  ApiError, listUploadedVideos, uploadCourseVideo, type CourseVideo,
} from './api'
import { createVideoUploader } from './videoUpload'
import { createGenerationQueue } from './videoGeneration'
import CourseVideoRow from './components/CourseVideoRow.vue'

const props = defineProps<{ userId: string; courseId: string; canUpload: boolean; roleJustChecked?: boolean }>()
const emit = defineEmits<{ sessionExpired: []; accessDenied: []; review: [video: CourseVideo]; closeUpload: [] }>()
const uploadOpen = defineModel<boolean>('uploadOpen', { required: true })

const enqueue = createGenerationQueue()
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
const count = computed(() => listError.value || (loading.value && !videos.value.length) ? null : videos.value.length)
const uploadNotice = computed(() => uploading.value ? '视频正在上传…' : uploadError.value || uploadSuccess.value)
let listRequest = 0

function handleAccessDenied(): void {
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
    accessDenied.value = false
  } catch (failure) {
    if (requests.signal.aborted || revision !== listRequest) return
    videos.value = []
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

defineExpose({ videos, count, loading, refreshVideos, uploading, accessDenied, uploadNotice, uploadError, focusUpload })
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
              <th v-if="canUpload" scope="col" class="progress">生成进度</th>
              <th scope="col" class="status">发布状态</th>
              <th scope="col" class="actions">下一步</th>
            </tr>
          </thead>
          <CourseVideoRow v-for="video in videos" :key="video.id" :video="video" :teacher="canUpload"
                          :uploading="uploading" :enqueue="enqueue" @review="emit('review', $event)"
                          @session-expired="emit('sessionExpired')" @access-denied="handleAccessDenied" />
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
.video-table thead th:last-child { border-top-right-radius: var(--radius-lg); }
.video-table .date { width: 15%; }
.video-table .progress { width: 14%; }
.video-table .status { width: 12%; }
.video-table .actions { width: 14rem; }
@media (max-width: 960px) {
  .video-table thead th { padding-inline: var(--s3); }
  .video-table .actions { width: 12rem; }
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
}
</style>
