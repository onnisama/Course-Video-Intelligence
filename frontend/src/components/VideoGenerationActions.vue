<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { ApiError, getProcessingAuthorization, videoTransport, type CourseVideo, type ProcessingAuthorization } from '../api'
import { acceptsAttempt, canStart, generationApi, permitsGeneration, type GenerationStatus } from '../generation'
import ProcessingAuthorizationPanel from './ProcessingAuthorizationPanel.vue'

const props = defineProps<{ video: CourseVideo }>()
const emit = defineEmits<{
  generated: [event: { courseId: string; videoId: string; taskId: string }]
  close: []; sessionExpired: []; accessDenied: []
}>()
const scope = ref<ProcessingAuthorization | null>(null)
const status = ref<GenerationStatus | null>(null)
const attempt = computed(() => status.value?.generation)
const busy = ref(false)
const failure = ref('')
const checked = ref('')
const now = ref(Date.now())
const ready = computed(() => !busy.value && !failure.value && canStart(status.value) &&
  permitsGeneration(scope.value, now.value))
let request = new AbortController()
let timer: ReturnType<typeof setTimeout>
const clock = setInterval(() => { now.value = Date.now() }, 1000)
let notified = ''

async function update(start = false) {
  if (busy.value || (start && !ready.value)) return
  clearTimeout(timer)
  const { courseId, id: videoId } = props.video
  const api = generationApi(videoTransport(props.video))
  const { signal } = request
  const previous = attempt.value
  busy.value = true
  failure.value = ''
  let sent = false
  const timeout = setTimeout(() => { if (request.signal === signal) request.abort() }, 15000)
  try {
    if (start) {
      const record = await getProcessingAuthorization(courseId, videoId, signal)
      if (signal.aborted) return
      scope.value = record
      if (!permitsGeneration(record, Date.now())) return
      sent = true
      const accepted = await api.start(previous?.progress === 'failed', signal)
      if (signal.aborted) return
      if (!accepted.task_id || !Number.isSafeInteger(accepted.attempt_no) ||
          accepted.attempt_no <= (previous?.attempt_no ?? 0)) throw new Error('受理结果待核对')
      status.value = {
        video_status: 'draft',
        generation: { ...accepted, progress: 'processing', failure_reason: null },
      }
    } else {
      const result = await api.read(signal)
      if (signal.aborted) return
      if (!acceptsAttempt(previous ?? null, result.generation)) throw new Error('任务状态已过期')
      status.value = result
      const task = result.generation
      if (task?.progress === 'succeeded' && task.task_id !== notified &&
          (previous?.progress === 'processing' || props.video.status === 'draft')) {
        notified = task.task_id
        emit('generated', { courseId, videoId, taskId: task.task_id })
      }
    }
    checked.value = new Date().toLocaleTimeString('zh-CN')
    if (attempt.value?.progress === 'processing') timer = setTimeout(() => update(), 2500)
  } catch (error) {
    if (request.signal !== signal) return
    if (error instanceof ApiError) {
      if (error.status === 401) return emit('sessionExpired')
      if (error.status === 403) return emit('accessDenied')
      if (error.code?.startsWith('AUTHORIZATION_')) {
        scope.value = null
        failure.value = '外发授权已失效或范围不足，请重新确认授权并刷新进度。'
        return
      }
      if (sent && error.status === 409) {
        failure.value = '任务状态已变化，请刷新进度。'
        timer = setTimeout(() => update(), 0)
        return
      }
    }
    failure.value = sent ? '提交结果待核对，请先刷新进度。' : '进度查询失败，请手动刷新。'
  } finally {
    clearTimeout(timeout)
    if (request.signal === signal) {
      busy.value = false
      if (signal.aborted) request = new AbortController()
    }
  }
}

function cancel() {
  clearTimeout(timer)
  const previous = request
  request = new AbortController()
  previous.abort()
}

watch([() => props.video.courseId, () => props.video.id], () => {
  cancel()
  status.value = scope.value = null
  checked.value = notified = ''
  busy.value = false
  void update()
}, { immediate: true })
onBeforeUnmount(() => { cancel(); clearInterval(clock) })
</script>

<template>
  <section class="generation" aria-label="生成字幕和章节">
    <header>
      <h3 tabindex="-1">{{ video.title }}</h3>
      <span class="badge" :data-status="attempt?.progress" role="status">
        {{ !status ? (busy ? '正在查询…' : '状态未知') : !attempt ? '尚未生成' :
          attempt.progress === 'processing' ? '处理中' : attempt.progress === 'failed' ? '生成失败' : '生成成功' }}
      </span>
      <span v-if="attempt" class="hint">第 {{ attempt.attempt_no }} 次</span>
      <span v-if="checked" class="hint">{{ checked }} 更新</span>
      <button class="link" type="button" :disabled="busy" @click="update()">刷新进度</button>
    </header>
    <p v-if="failure" role="alert" class="error">{{ failure }}</p>
    <p v-if="attempt?.progress === 'failed'" class="error">{{ attempt.failure_reason || '本次处理未完成。' }}</p>
    <div v-if="canStart(status)" class="action">
      <button class="primary" :disabled="!ready" type="button" @click="update(true)">
        {{ attempt ? '使用原视频重试' : '开始生成' }}
      </button>
      <span class="hint" v-if="!permitsGeneration(scope, now)">请授权 ASR 和 LLM 处理音频与字幕文本，选择「生成字幕、章节和摘要」。</span>
    </div>
    <ProcessingAuthorizationPanel :key="video.courseId + video.id" :video="video"
      @scope="scope = $event" @close="emit('close')" @session-expired="emit('sessionExpired')"
      @access-denied="emit('accessDenied')" />
  </section>
</template>

<style scoped>
.generation { display: grid; gap: var(--s3); padding-block: var(--s4); overflow-wrap: anywhere; }
header, .action { display: flex; align-items: center; flex-wrap: wrap; gap: var(--s3); }
</style>
