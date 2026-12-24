<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  ApiError, listUploadedVideos, uploadCourseVideo, type CourseVideo, type VideoStatus,
} from './api'
import { createVideoUploader } from './videoUpload'
import VideoGenerationActions from './components/VideoGenerationActions.vue'

const props = defineProps<{ userId: string; courseId: string; canUpload: boolean; roleJustChecked?: boolean }>()
const emit = defineEmits<{ sessionExpired: []; accessDenied: []; review: [video: CourseVideo] }>()

const STATUS_LABELS: Record<VideoStatus, string> = {
  draft: '草稿',
  pending_review: '待审核',
  published: '已发布',
}
const uploadTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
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
const authorizationVideo = ref<CourseVideo | null>(null)

const generationPanel = ref<HTMLElement>()
let listRequest = 0

async function openGeneration(video: CourseVideo) {
  authorizationVideo.value = video
  await nextTick()
  generationPanel.value?.focus()
}

function generated(event: { courseId: string; videoId: string }) {
  if (event.courseId === props.courseId && event.videoId === authorizationVideo.value?.id) void refreshVideos()
}

function handleAccessDenied(): void {
  authorizationVideo.value = null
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
    if (authorizationVideo.value) {
      authorizationVideo.value = result.find(video => video.id === authorizationVideo.value?.id) ?? null
    }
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

async function submitUpload(): Promise<void> {
  const file = selectedFile.value
  if (!props.canUpload || accessDenied.value || loading.value || uploading.value || !file) return

  uploading.value = true
  uploadError.value = ''
  uploadSuccess.value = ''
  try {
    const record = await uploadVideo(props.userId, props.courseId, file, title.value, requests.signal)
    if (requests.signal.aborted) return
    uploadSuccess.value = `已上传「${record.title}」。`
    title.value = ''
    selectedFile.value = null
    if (fileInput.value) fileInput.value.value = ''
    await refreshVideos()
  } catch (failure) {
    if (requests.signal.aborted) return
    if (failure instanceof ApiError && failure.status === 401) {
      emit('sessionExpired')
      return
    }
    uploadError.value = describeUploadError(failure)
    if (failure instanceof ApiError && failure.status === 403 && failure.detail.code === 'FORBIDDEN') {
      await refreshVideos()
    }
  } finally {
    uploading.value = false
  }
}

onMounted(refreshVideos)
onBeforeUnmount(() => requests.abort())
</script>

<template>
  <div class="course-videos">
    <form v-if="canUpload && !accessDenied" class="video-upload" :aria-busy="uploading" @submit.prevent="submitUpload">
      <h4>上传视频</h4>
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
        <button class="primary compact" type="submit" :disabled="!selectedFile || loading || uploading">
          {{ uploading ? '正在上传…' : '上传' }}
        </button>
      </div>
      <p id="video-format" class="hint">MP4（H.264 视频、AAC 音频）</p>
      <p v-if="uploadError" class="feedback-error" role="alert">{{ uploadError }}</p>
      <p v-if="uploadSuccess" class="feedback-success" role="status">{{ uploadSuccess }}</p>
    </form>

    <section class="video-list" aria-labelledby="video-list-title" :aria-busy="loading">
      <header class="video-list-head">
        <h4 id="video-list-title">已上传视频</h4>
        <button class="link refresh-list" type="button" :disabled="loading || uploading" @click="refreshVideos">
          刷新列表
        </button>
      </header>
      <p v-if="listError" class="feedback-error" role="alert">{{ listError }}</p>
      <p v-else-if="loading && !videos.length" class="hint" role="status">正在加载视频…</p>
      <p v-else-if="!videos.length" class="empty">本课暂无上传记录。</p>
      <div v-if="videos.length" class="video-table-wrap" role="region" aria-labelledby="video-list-title" tabindex="0">
        <table class="video-table" aria-labelledby="video-list-title">
          <thead>
            <tr>
              <th scope="col">视频名称</th>
              <th scope="col">原文件名</th>
              <th scope="col">上传时间</th>
              <th scope="col">状态</th>
              <th scope="col">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="video in videos" :key="video.id">
              <th scope="row">{{ video.title }}</th>
              <td>{{ video.originalFilename }}</td>
              <td><time :datetime="video.uploadedAt">{{ uploadTime.format(new Date(video.uploadedAt)) }}</time></td>
              <td><span class="badge" :data-status="video.status">{{ STATUS_LABELS[video.status] }}</span></td>
              <td>
                <div class="video-actions">
                  <button v-if="canUpload" class="link" type="button" :aria-label="`授权与生成：${video.title}`"
                          @click="openGeneration(video)">授权与生成</button>
                  <button v-if="video.status !== 'draft'" class="link" type="button" :disabled="uploading"
                          :aria-label="`校对字幕：${video.title}`" @click="emit('review', video)">校对字幕</button>
                  <span v-else-if="!canUpload" class="hint">尚不可审核</span>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="canUpload && authorizationVideo" ref="generationPanel" tabindex="-1">
        <VideoGenerationActions :key="authorizationVideo.id" :video="authorizationVideo"
          @generated="generated" @close="authorizationVideo = null" @session-expired="emit('sessionExpired')"
          @access-denied="handleAccessDenied" />
      </div>
    </section>
  </div>
</template>

<style scoped>
.video-actions { display: flex; gap: var(--s3); flex-wrap: wrap; }
.course-videos { display: grid; gap: 1.4rem; margin-block-start: 1.4rem; min-width: 0; }
.course-videos h4 { margin: 0; font-size: var(--text-base); }
.video-upload, .video-table-wrap { border-radius: var(--radius); }
.video-upload { padding: 1rem; background: var(--surface); border: var(--border); }
.upload-fields {
  display: grid;
  grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr) auto;
  align-items: end;
  gap: .75rem;
  margin-block: .85rem .55rem;
}
.upload-fields input { min-width: 0; min-height: 2.5rem; padding: .45rem .65rem; }
.upload-fields input[type='file'] { overflow: hidden; }
.feedback-error, .feedback-success { margin: .65rem 0 0; font-size: var(--text-sm); overflow-wrap: anywhere; }
.feedback-error { color: var(--error); }
.feedback-success { color: var(--success); }
.video-list { display: grid; gap: .7rem; min-width: 0; }
.video-list-head { display: flex; align-items: baseline; justify-content: space-between; gap: .75rem; }
.refresh-list { min-height: 2rem; white-space: nowrap; }
.refresh-list:disabled { opacity: .55; }
.video-table-wrap { overflow-x: auto; border: var(--border); }
.video-table { width: 100%; min-width: 31rem; border-collapse: collapse; text-align: left; font-size: var(--text-sm); }
.video-table th, .video-table td { padding: .65rem .75rem; vertical-align: top; overflow-wrap: anywhere; }
.video-table thead { background: var(--surface); }
.video-table tbody tr { border-block-start: var(--border); }
.video-table time { white-space: nowrap; }
@media (max-width: 46rem) {
  .upload-fields { grid-template-columns: 1fr; }
  .upload-fields button { justify-self: start; }
}
</style>
