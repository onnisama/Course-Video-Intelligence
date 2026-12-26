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
const panel = ref<InstanceType<typeof ProcessingAuthorizationPanel>>()
const checking = ref(false)
const scope = ref<ProcessingAuthorization | null>(null)
const status = ref<GenerationStatus | null>(null)
const attempt = computed(() => status.value?.generation)
const busy = ref(false)
const failure = ref('')
const scopeError = ref('')
const conflict = ref('')
const checked = ref('')
const now = ref(Date.now())
const ready = computed(() => !busy.value && !panel.value?.busy && !failure.value && !conflict.value &&
  canStart(status.value) &&
  permitsGeneration(scope.value, now.value))
let request = new AbortController()
let timer: ReturnType<typeof setTimeout>
const clock = setInterval(() => { now.value = Date.now() }, 1000)
let notified = ''

watch(scope, value => {
  if (permitsGeneration(value, Date.now())) scopeError.value = ''
})

async function update(start = false, verifyConflict = false) {
  if (busy.value || (start && !ready.value)) return
  clearTimeout(timer)
  const { courseId, id: videoId } = props.video
  const api = generationApi(videoTransport(props.video))
  const { signal } = request
  const previous = attempt.value
  busy.value = true
  if (!verifyConflict) conflict.value = ''
  failure.value = ''
  checking.value = start || verifyConflict
  let sent = false
  let recheck = false
  const timeout = setTimeout(() => { if (request.signal === signal) request.abort() }, 15000)
  try {
    if (start) {
      const record = await getProcessingAuthorization(courseId, videoId, signal)
      if (signal.aborted) return
      scope.value = record
      if (!permitsGeneration(record, Date.now())) {
        scopeError.value = '当前授权已失效或范围不足，请重新确认完整外发范围。'
        return
      }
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
      if (verifyConflict && canStart(result)) {
        const record = await getProcessingAuthorization(courseId, videoId, signal)
        if (signal.aborted) return
        scope.value = record
      }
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
      if (error.status === 403 && error.code === 'ORIGIN_FORBIDDEN') {
        failure.value = '请求来源校验失败，已停止提交。请从系统入口重新打开页面。'
        return
      }
      if (error.status === 403) return emit('accessDenied')
      if (error.code?.startsWith('AUTHORIZATION_')) {
        scope.value = null
        scopeError.value = '外发授权已失效或范围不足，请重新确认授权。'
        return
      }
      if (sent && error.status === 409) {
        // 自动复核只读一次。保留拒绝原因，避免仍为 failed 时无提示地开放重试。
        conflict.value = error.code === 'TASK_NOT_RETRYABLE'
          ? '当前任务无法重试，请核对原视频和任务状态后刷新进度。'
          : '任务状态已变化，已请求最新进度。'
        recheck = true
        return
      }
    }
    failure.value = sent ? '提交结果待核对，请先刷新进度。' : '进度查询失败，请手动刷新。'
  } finally {
    clearTimeout(timeout)
    if (request.signal === signal) {
      busy.value = checking.value = false
      if (signal.aborted) request = new AbortController()
      if (recheck) void update(false, true)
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
  checked.value = scopeError.value = notified = ''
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
      <button class="link close" type="button" @click="emit('close')">关闭生成面板</button>
    </header>
    <p v-if="failure" role="alert" class="error">{{ failure }}</p>
    <p v-if="scopeError" role="alert" class="error">{{ scopeError }}</p>
    <p v-if="conflict" role="alert" class="error">{{ conflict }}</p>
    <p v-if="attempt?.progress === 'failed'" class="error">{{ attempt.failure_reason || '本次处理未完成。' }}</p>
    <div v-if="canStart(status)" class="action">
      <button class="primary" :disabled="!ready" type="button" @click="update(true)">
        {{ attempt ? '使用原视频重试' : '开始生成' }}
      </button>
      <span class="hint" v-if="!permitsGeneration(scope, now)">请授权 ASR（阿里云百炼）和 LLM（同济大学 AI 平台）处理音频与字幕文本，选择「生成字幕、章节和摘要」。</span>
    </div>
    <ProcessingAuthorizationPanel ref="panel" :key="video.courseId + video.id" v-model="scope"
      :video="video" :checking="checking" @session-expired="emit('sessionExpired')"
      @access-denied="emit('accessDenied')" />
  </section>
</template>

<style scoped>
.generation {
  display: grid; gap: var(--s3); padding: var(--s4); overflow-wrap: anywhere;
  background: var(--paper); border: var(--border); border-radius: var(--radius); box-shadow: var(--shadow);
}
.close { margin-inline-start: auto; }
header, .action { display: flex; align-items: center; flex-wrap: wrap; gap: var(--s3); }
</style>
