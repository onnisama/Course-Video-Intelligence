<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  ApiError, listUploadedVideos, uploadCourseVideo, type CourseVideo,
} from './api'
import { createVideoUploader } from './videoUpload'
import { createGenerationQueue } from './videoGeneration'
import {
  createUploadProgressTracker,
  formatEta,
  formatFileSize,
  formatTransferSpeed,
  type UploadTelemetry,
} from './uploadProgress'
import { isSupportedMp4File, suggestVideoTitle } from './learningHelpers'
import CourseVideoRow from './components/CourseVideoRow.vue'

const props = defineProps<{ userId: string; courseId: string; canUpload: boolean; roleJustChecked?: boolean }>()
const emit = defineEmits<{
  sessionExpired: []
  accessDenied: []
  review: [video: CourseVideo]
  closeUpload: []
  videosLoaded: [items: CourseVideo[]]
}>()
const uploadOpen = defineModel<boolean>('uploadOpen', { required: true })

const enqueue = createGenerationQueue()
const requests = new AbortController()
const uploadVideo = createVideoUploader(uploadCourseVideo)
const videos = ref<CourseVideo[]>([])
const loading = ref(true)
const listError = ref('')
const accessDenied = ref(false)
const title = ref('')
const autoFilledTitle = ref('')
const keepOpenAfterUpload = ref(false)
const selectedFile = ref<File | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const uploading = ref(false)
const dragOver = ref(false)
const uploadError = ref('')
const uploadSuccess = ref('')
const uploadCancelledNotice = ref('')
const tracker = createUploadProgressTracker(0)
const telemetry = ref<UploadTelemetry>(tracker.snapshot())
let uploadAbort: AbortController | undefined
let listRequest = 0

const count = computed(() => listError.value || (loading.value && !videos.value.length) ? null : videos.value.length)
const uploadNotice = computed(() => {
  if (!uploading.value) return uploadError.value || uploadSuccess.value || uploadCancelledNotice.value
  if (telemetry.value.phase === 'hashing') return `正在校验文件指纹 ${telemetry.value.percent}%`
  if (telemetry.value.phase === 'processing') return '文件已送达，正在校验编码并入库…'
  const speed = telemetry.value.bytesPerSecond > 0 ? ` · ${formatTransferSpeed(telemetry.value.bytesPerSecond)}` : ''
  return `正在上传 ${telemetry.value.percent}%${speed}`
})

const phaseStep = computed(() => {
  if (telemetry.value.phase === 'hashing') return 1
  if (telemetry.value.phase === 'uploading') return 2
  if (telemetry.value.phase === 'processing') return 3
  return 0
})

const phaseTitle = computed(() => {
  if (telemetry.value.phase === 'hashing') return '正在校验本地文件指纹（确保断网重试不重复入库）'
  if (telemetry.value.phase === 'processing') return '文件已送达服务器，正在校验音视频编码并入库…'
  return '正在上传视频文件到课程存储'
})

const selectedSizeLabel = computed(() => selectedFile.value ? formatFileSize(selectedFile.value.size) : '')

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
    emit('videosLoaded', result)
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

function applySelectedFile(file: File | null): void {
  uploadError.value = ''
  uploadSuccess.value = ''
  uploadCancelledNotice.value = ''
  if (!file) {
    selectedFile.value = null
    return
  }
  if (!isSupportedMp4File(file)) {
    selectedFile.value = null
    if (fileInput.value) fileInput.value.value = ''
    if (title.value === autoFilledTitle.value) {
      title.value = ''
      autoFilledTitle.value = ''
    }
    telemetry.value = tracker.reset(0)
    uploadError.value = '暂仅支持 MP4（H.264 视频、AAC 音频）文件，已清除原文件选择，请重新选择合法 MP4。'
    return
  }
  selectedFile.value = file
  const suggested = suggestVideoTitle(file.name)
  if (!title.value.trim() || title.value === autoFilledTitle.value) {
    title.value = suggested
    autoFilledTitle.value = suggested
  }
  telemetry.value = tracker.reset(file.size)
}

function selectFile(event: Event): void {
  const input = event.target as HTMLInputElement
  applySelectedFile(input.files?.[0] ?? null)
}

function clearSelectedFile(): void {
  if (uploading.value) return
  if (title.value === autoFilledTitle.value) {
    title.value = ''
    autoFilledTitle.value = ''
  }
  selectedFile.value = null
  if (fileInput.value) fileInput.value.value = ''
  telemetry.value = tracker.reset(0)
  fileInput.value?.focus()
}

function onDragOver(event: DragEvent): void {
  if (uploading.value) return
  event.preventDefault()
  dragOver.value = true
}

function onDragLeave(): void {
  dragOver.value = false
}

function onDrop(event: DragEvent): void {
  dragOver.value = false
  if (uploading.value) return
  event.preventDefault()
  const file = event.dataTransfer?.files?.[0] ?? null
  if (!file) return
  applySelectedFile(file)
}

function cancelUpload(): void {
  if (!uploading.value || !uploadAbort) return
  uploadAbort.abort()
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
        return `文件超过单文件上限（${formatFileSize(limit)}，${limit.toLocaleString('zh-CN')} 字节）。`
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

  const controller = new AbortController()
  const onParentAbort = () => controller.abort()
  requests.signal.addEventListener('abort', onParentAbort, { once: true })
  uploadAbort = controller

  uploading.value = true
  window.addEventListener('beforeunload', warnBeforeUnload)
  uploadError.value = ''
  uploadSuccess.value = ''
  uploadCancelledNotice.value = ''
  telemetry.value = tracker.reset(file.size)

  try {
    const record = await uploadVideo(
      props.userId,
      props.courseId,
      file,
      title.value,
      controller.signal,
      event => {
        if (event.phase === 'hashing') {
          telemetry.value = tracker.onHashProgress(event.loaded, event.total)
        } else {
          telemetry.value = tracker.onUploadProgress(event.loaded, event.total)
        }
      },
    )
    if (requests.signal.aborted) return
    telemetry.value = tracker.markProcessing()
    uploadSuccess.value = `已成功上传「${record.title}」（${formatFileSize(file.size)}）。可在下方列表点击「生成字幕与章节」启动 AI 转写。`
    title.value = ''
    autoFilledTitle.value = ''
    selectedFile.value = null
    if (fileInput.value) fileInput.value.value = ''
    if (keepOpenAfterUpload.value) {
      fileInput.value?.focus()
    } else {
      uploadOpen.value = false
    }
    await refreshVideos()
  } catch (failure) {
    if (requests.signal.aborted) return
    if (failure instanceof DOMException && failure.name === 'AbortError') {
      uploadCancelledNotice.value = '已取消本次上传，可随时重新提交。'
      return
    }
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
    requests.signal.removeEventListener('abort', onParentAbort)
    if (uploadAbort === controller) uploadAbort = undefined
    window.removeEventListener('beforeunload', warnBeforeUnload)
    uploading.value = false
    telemetry.value = tracker.reset(selectedFile.value?.size ?? 0)
  }
}

onMounted(refreshVideos)
onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', warnBeforeUnload)
  uploadAbort?.abort()
  requests.abort()
})

defineExpose({ videos, count, loading, refreshVideos, uploading, accessDenied, uploadNotice, uploadError, focusUpload })
</script>

<template>
  <div class="course-videos">
    <form
      v-if="canUpload && !accessDenied"
      v-show="uploadOpen"
      id="course-upload"
      class="video-upload"
      tabindex="-1"
      aria-labelledby="upload-heading"
      :aria-busy="uploading"
      @submit.prevent="submitUpload"
      @keydown.esc="!uploading && emit('closeUpload')"
    >
      <header class="upload-head">
        <div>
          <h2 id="upload-heading">上传课程视频</h2>
          <p id="video-format" class="hint">仅支持 MP4（H.264 视频、AAC 音频），建议单节录播控制在服务端大小上限内；上传过程实时显示进度与网速。</p>
        </div>
      </header>

      <!-- Drag & Drop Zone -->
      <div
        v-show="!uploading"
        class="dropzone"
        :class="{ over: dragOver, selected: !!selectedFile }"
        @dragover="onDragOver"
        @dragleave="onDragLeave"
        @drop="onDrop"
      >
        <input
          id="video-file"
          ref="fileInput"
          class="file-native"
          type="file"
          accept=".mp4,video/mp4"
          aria-describedby="video-format"
          :disabled="uploading"
          @change="selectFile"
        >
        <template v-if="!selectedFile">
          <span class="dz-icon" aria-hidden="true">
            <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 15V3m-5 5 5-5 5 5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4" />
            </svg>
          </span>
          <div class="dz-copy">
            <strong>将 MP4 视频拖到此处，或 <label for="video-file" class="dz-pick">浏览本地文件</label></strong>
            <span>上传支持幂等续传校验，断网后重选同文件不会产生重复记录</span>
          </div>
        </template>
        <div v-else class="file-chip">
          <span class="chip-icon" aria-hidden="true">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round">
              <rect x="3" y="5" width="18" height="14" rx="3" />
              <path d="M10 9v6l5-3z" fill="currentColor" stroke="none" />
            </svg>
          </span>
          <div class="chip-meta">
            <strong>{{ selectedFile.name }}</strong>
            <span class="tabular">{{ selectedSizeLabel }} · MP4 视频文件</span>
          </div>
          <label for="video-file" class="link chip-replace">更换文件</label>
          <button type="button" class="chip-remove" aria-label="清除所选文件" @click="clearSelectedFile">
            <svg width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">
              <path d="M5 5l10 10M15 5 5 15" />
            </svg>
          </button>
        </div>
      </div>

      <!-- Real-time 3-stage upload telemetry -->
      <div v-if="uploading" class="telemetry-card" role="status" aria-live="polite">
        <div class="steps-row" aria-hidden="true">
          <span class="step" :class="{ active: phaseStep === 1, done: phaseStep > 1 }">
            <i>{{ phaseStep > 1 ? '✓' : '1' }}</i>校验文件指纹
          </span>
          <span class="step-line" :class="{ done: phaseStep > 1 }"></span>
          <span class="step" :class="{ active: phaseStep === 2, done: phaseStep > 2 }">
            <i>{{ phaseStep > 2 ? '✓' : '2' }}</i>传输视频文件
          </span>
          <span class="step-line" :class="{ done: phaseStep > 2 }"></span>
          <span class="step" :class="{ active: phaseStep === 3 }">
            <i>3</i>编码校验入库
          </span>
        </div>

        <div class="telemetry-head">
          <span class="phase-label">{{ phaseTitle }}</span>
          <strong class="percent tabular">{{ telemetry.percent }}%</strong>
        </div>

        <div class="progress-track" role="progressbar" :aria-valuenow="telemetry.percent" aria-valuemin="0" aria-valuemax="100">
          <div
            class="progress-fill"
            :class="{ processing: telemetry.phase === 'processing' }"
            :style="{ width: `${telemetry.phase === 'processing' ? 100 : telemetry.percent}%` }"
          ></div>
        </div>

        <div class="telemetry-stats tabular">
          <span class="stat-item">
            <span class="stat-label">已处理</span>
            <strong>{{ formatFileSize(telemetry.loadedBytes) }} / {{ formatFileSize(telemetry.totalBytes) }}</strong>
          </span>
          <span v-if="telemetry.phase === 'uploading'" class="stat-item">
            <span class="stat-label">当前速度</span>
            <strong>{{ formatTransferSpeed(telemetry.bytesPerSecond) }}</strong>
          </span>
          <span v-if="telemetry.phase === 'uploading'" class="stat-item">
            <span class="stat-label">预计剩余</span>
            <strong>{{ formatEta(telemetry.etaSeconds) }}</strong>
          </span>
          <span v-if="telemetry.phase === 'processing'" class="stat-item processing-hint">
            FFmpeg 正在核验封装与音视频轨完整性，请勿关闭页面…
          </span>
          <button type="button" class="link cancel-btn" @click="cancelUpload">取消上传</button>
        </div>
      </div>

      <div v-else class="upload-fields">
        <div class="field">
          <label for="video-title">视频名称（可选，已自动带出文件名）</label>
          <input id="video-title" v-model="title" type="text" :disabled="uploading" placeholder="留空则默认使用原文件名">
        </div>
        <button class="primary" type="submit" :disabled="!selectedFile || loading || uploading">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M12 15V3m-5 5 5-5 5 5" />
          </svg>
          开始上传
        </button>
        <label class="keep-open-toggle">
          <input v-model="keepOpenAfterUpload" type="checkbox" :disabled="uploading">
          <span>上传完成后保持展开，方便继续上传下一节</span>
        </label>
      </div>
    </form>

    <p v-if="uploadError" class="error" role="alert">{{ uploadError }}</p>
    <p v-else-if="uploadCancelledNotice" class="feedback-neutral" role="status">{{ uploadCancelledNotice }}</p>
    <p v-else-if="uploadSuccess" class="feedback-success" role="status">{{ uploadSuccess }}</p>

    <section class="video-list" aria-label="已上传视频" :aria-busy="loading">
      <p v-if="listError" class="error" role="alert">{{ listError }}</p>
      <div v-else-if="loading && !videos.length" class="video-table-wrap sk-table" role="status" aria-label="正在加载视频列表">
        <div v-for="n in 3" :key="n" class="sk-video-row" aria-hidden="true">
          <div class="skeleton sk-icon"></div>
          <div class="skeleton sk-name"></div>
          <div class="skeleton sk-badge"></div>
          <div class="skeleton sk-action"></div>
        </div>
      </div>
      <div v-else-if="!videos.length" class="empty">
        <span class="empty-icon" aria-hidden="true">
          <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"
               stroke-linecap="round" stroke-linejoin="round">
            <rect x="2" y="4" width="20" height="16" rx="3"/><path d="M10 9v6l5-3z" fill="currentColor" stroke="none"/>
          </svg>
        </span>
        <h2>本课暂无上传记录</h2>
        <p v-if="canUpload && !uploadOpen" class="hint">点击右上角「上传视频」，添加本课的第一条录像。</p>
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
  border-radius: var(--radius-lg);
  background: var(--paper);
  box-shadow: var(--shadow-card);
}
.video-upload {
  padding: var(--s5) var(--s6);
  display: grid;
  gap: var(--s4);
}
.upload-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--s4);
}
.upload-head h2, .empty h2 { font-size: var(--text-lg); color: var(--ink); }
.upload-head p { margin-top: 2px; font-size: var(--text-xs); }

.dropzone {
  position: relative;
  display: flex;
  align-items: center;
  gap: var(--s4);
  padding: 20px 22px;
  border-radius: var(--radius);
  border: 1.5px dashed var(--control-line);
  background: var(--canvas);
  transition: border-color var(--dur-fast) var(--ease-out), background-color var(--dur-fast) var(--ease-out);
}
.dropzone:hover, .dropzone.over {
  border-color: var(--accent);
  background: var(--accent-soft);
}
.dropzone.selected {
  border-style: solid;
  border-color: var(--accent-border);
  background: var(--paper);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.8);
}
.file-native {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}
.dropzone:focus-within {
  box-shadow: 0 0 0 2px var(--paper), 0 0 0 4px var(--accent);
}
.dz-icon {
  flex: none;
  display: grid;
  place-items: center;
  width: 44px;
  height: 44px;
  border-radius: var(--radius);
  background: var(--paper);
  color: var(--accent);
  box-shadow: var(--shadow-card);
}
.dz-copy {
  display: grid;
  gap: 2px;
  min-width: 0;
  font-size: var(--text-sm);
}
.dz-copy strong { font-weight: 600; color: var(--ink); }
.dz-copy span { font-size: var(--text-xs); color: var(--muted); }
.dz-pick {
  color: var(--accent);
  font-weight: 600;
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 3px;
}
.file-chip {
  width: 100%;
  display: flex;
  align-items: center;
  gap: var(--s3);
  min-width: 0;
}
.chip-icon {
  flex: none;
  display: grid;
  place-items: center;
  width: 38px;
  height: 38px;
  border-radius: var(--radius-sm);
  background: var(--accent-soft);
  color: var(--accent);
}
.chip-meta {
  flex: 1 1 auto;
  min-width: 0;
  display: grid;
  gap: 2px;
}
.chip-meta strong {
  font-size: var(--text-sm);
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.chip-meta span {
  font-size: var(--text-xs);
  color: var(--muted);
}
.chip-replace {
  flex: none;
  font-size: var(--text-xs);
  cursor: pointer;
}
.chip-remove {
  flex: none;
  width: 30px;
  height: 30px;
  border-radius: var(--radius-sm);
  display: grid;
  place-items: center;
  color: var(--muted);
  transition: background-color var(--dur-fast) var(--ease-out), color var(--dur-fast) var(--ease-out);
}
.chip-remove:hover { background: var(--error-soft); color: var(--error); }

/* Upload telemetry */
.telemetry-card {
  display: grid;
  gap: var(--s3);
  padding: var(--s4) var(--s5);
  border-radius: var(--radius);
  background: var(--canvas);
  box-shadow: inset 0 0 0 1px var(--rule);
}
.steps-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--text-xs);
  color: var(--subtle);
}
.step {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
  font-weight: 500;
}
.step i {
  font-style: normal;
  display: grid;
  place-items: center;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--surface);
  color: var(--muted);
  font: 700 0.7rem/1 var(--mono);
}
.step.active { color: var(--ink); font-weight: 600; }
.step.active i { background: var(--accent); color: #fff; }
.step.done { color: var(--success); }
.step.done i { background: var(--success-soft); color: var(--success); }
.step-line {
  flex: 1 1 20px;
  height: 1px;
  background: var(--rule-strong);
}
.step-line.done { background: var(--success); }
.telemetry-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--s3);
}
.phase-label {
  font-size: var(--text-sm);
  font-weight: 600;
  color: var(--ink);
}
.percent {
  font: 700 var(--text-lg)/1 var(--mono);
  color: var(--accent);
}
.progress-track {
  width: 100%;
  height: 8px;
  border-radius: var(--pill);
  background: var(--surface-hover);
  overflow: hidden;
}
.progress-fill {
  height: 100%;
  border-radius: inherit;
  background: var(--accent);
  transition: width 160ms linear;
}
.progress-fill.processing {
  background: linear-gradient(90deg, var(--accent) 0%, #3b82f6 50%, var(--accent) 100%);
  background-size: 200% 100%;
  animation: progress-stripe 1.4s linear infinite;
}
@keyframes progress-stripe {
  0% { background-position: 100% 0; }
  100% { background-position: -100% 0; }
}
.telemetry-stats {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--s2) var(--s6);
  font-size: var(--text-xs);
}
.stat-item {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
}
.stat-label { color: var(--subtle); }
.stat-item strong { color: var(--ink); font-family: var(--mono); font-weight: 600; }
.processing-hint { color: var(--accent); font-weight: 500; }
.cancel-btn {
  margin-left: auto;
  color: var(--error);
  font-size: var(--text-xs);
}

.upload-fields {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: end;
  gap: var(--s4);
}
.upload-fields input[type="text"] { height: var(--control-height); font-size: var(--text-sm); }
.keep-open-toggle {
  grid-column: 1 / -1;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: var(--text-xs);
  color: var(--muted);
  cursor: pointer;
  width: fit-content;
}
.keep-open-toggle input {
  width: 15px;
  height: 15px;
  min-height: 0;
  margin: 0;
  accent-color: var(--accent);
}
.feedback-success, .feedback-neutral, .course-videos .error { margin: 0; overflow-wrap: anywhere; }
.feedback-success {
  border-radius: var(--radius);
  padding: var(--s3) var(--s4);
  background: var(--success-soft);
  color: var(--success);
  font-size: var(--text-sm);
  border: 1px solid rgba(15, 107, 75, 0.16);
}
.feedback-neutral {
  border-radius: var(--radius);
  padding: var(--s3) var(--s4);
  background: var(--surface);
  color: var(--muted);
  font-size: var(--text-sm);
}
.empty {
  text-align: center;
  padding: var(--s12) var(--s4);
  display: grid;
  justify-items: center;
  gap: var(--s2);
}
.empty-icon {
  display: grid;
  place-items: center;
  width: 56px;
  height: 56px;
  border-radius: 14px;
  background: var(--accent-soft);
  color: var(--accent);
  margin-bottom: var(--s2);
}
.sk-table { padding: var(--s3) var(--s5); display: grid; gap: var(--s3); }
.sk-video-row {
  display: grid;
  grid-template-columns: 36px minmax(0, 1fr) 88px 110px;
  align-items: center;
  gap: var(--s4);
  padding-block: var(--s2);
}
.sk-icon { width: 36px; height: 36px; border-radius: var(--radius); }
.sk-name { height: 16px; width: 62%; }
.sk-badge { height: 22px; border-radius: var(--pill); }
.sk-action { height: 18px; width: 80px; justify-self: end; }
.video-table {
  width: 100%;
  table-layout: fixed;
  border-spacing: 0;
  text-align: start;
  font-size: var(--text-sm);
}
.video-table th { text-align: start; }
.video-table thead th {
  padding: 11px var(--s5);
  background: var(--canvas);
  color: var(--muted);
  font-weight: 600;
  font-size: var(--text-xs);
}
.video-table thead th:first-child { border-top-left-radius: var(--radius-lg); }
.video-table thead th:last-child { border-top-right-radius: var(--radius-lg); }
.video-table .date { width: 14%; }
.video-table .progress { width: 16%; }
.video-table .status { width: 12%; }
.video-table .actions { width: 14rem; }
@media (prefers-reduced-motion: reduce) {
  .dropzone, .progress-fill { transition: none; }
  .progress-fill.processing { animation: none; }
}
@media (max-width: 960px) {
  .video-table thead th { padding-inline: var(--s3); }
  .video-table .actions { width: 12rem; }
}
@media (max-width: 800px) {
  .upload-fields { grid-template-columns: minmax(0, 1fr); }
  .video-upload { padding: var(--s4); }
  .dropzone { flex-direction: column; align-items: flex-start; padding: var(--s4); }
  .steps-row { flex-wrap: wrap; }
  .step-line { display: none; }
  .cancel-btn { margin-left: 0; }
  .video-table-wrap { background: none; box-shadow: none; }
  .video-table { display: grid; gap: var(--s3); grid-template-columns: minmax(0, 1fr); }
  .video-table thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .video-table tbody {
    display: block;
    border-radius: var(--radius);
    background: var(--paper);
    box-shadow: var(--shadow-card);
  }
}
</style>
