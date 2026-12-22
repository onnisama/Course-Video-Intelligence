<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

import {
  ApiError, confirmProcessingAuthorization, getProcessingAuthorization, revokeProcessingAuthorization,
  type CourseVideo, type ProcessingAuthorization, type ProcessingAuthorizationInput,
} from '../api'

const props = defineProps<{ video: CourseVideo }>()
const emit = defineEmits<{ close: []; sessionExpired: []; accessDenied: [] }>()
const requests = new AbortController()
const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const categoryLabels = { audio: '音频', subtitle_text: '字幕文本' }
const authorization = ref<ProcessingAuthorization | null>(null)
const busy = ref(false)
const loaded = ref(false)
const error = ref('')
const feedback = ref('')
const allowLlm = ref(false)
const categories = ref<ProcessingAuthorizationInput['data_categories']>([])
const purpose = ref('')
const expires = ref('')
const reviewed = ref(false)

function showError(failure: unknown): void {
  if (requests.signal.aborted) return
  if (failure instanceof ApiError) {
    if (failure.status === 401) {
      emit('sessionExpired')
      return
    }
    if (failure.status === 403 && failure.code === 'FORBIDDEN') {
      emit('accessDenied')
      return
    }
    if (failure.status === 403 || failure.status === 404) {
      loaded.value = false
      authorization.value = null
      error.value = failure.status === 403 ? '无法操作本视频的外发授权。' : '本课已找不到该视频。'
      return
    }
    if (failure.status === 422) {
      error.value = '请检查数据范围、处理目的和截止时间。'
      return
    }
  }
  error.value = '外发授权服务暂不可用，请重试。'
}

async function readAuthorization(): Promise<void> {
  busy.value = true
  error.value = ''
  feedback.value = ''
  try {
    const record = await getProcessingAuthorization(props.video.courseId, props.video.id, requests.signal)
    if (requests.signal.aborted) return
    authorization.value = record
    loaded.value = true
  } catch (failure) {
    showError(failure)
  } finally {
    busy.value = false
  }
}

async function submit(): Promise<void> {
  if (busy.value || !loaded.value || !reviewed.value || !categories.value.length) return
  const deadline = expires.value ? new Date(expires.value) : null
  if (deadline && !(deadline.getTime() > Date.now())) {
    error.value = '截止时间须晚于当前时间。'
    return
  }
  busy.value = true
  error.value = ''
  feedback.value = ''
  try {
    const record = await confirmProcessingAuthorization(props.video.courseId, props.video.id, {
      services: allowLlm.value ? ['asr', 'llm'] : ['asr'],
      data_categories: categories.value,
      purpose: purpose.value.trim(),
      valid_until: deadline?.toISOString() ?? null,
    })
    if (requests.signal.aborted) return
    authorization.value = record
    reviewed.value = false
    feedback.value = '已保存外发授权。'
  } catch (failure) {
    showError(failure)
  } finally {
    busy.value = false
  }
}

async function revoke(): Promise<void> {
  if (busy.value || !authorization.value) return
  busy.value = true
  error.value = ''
  feedback.value = ''
  try {
    await revokeProcessingAuthorization(props.video.courseId, props.video.id)
    if (requests.signal.aborted) return
    authorization.value = null
    reviewed.value = false
    feedback.value = '已撤销外发授权。'
  } catch (failure) {
    showError(failure)
  } finally {
    busy.value = false
  }
}

onMounted(readAuthorization)
onBeforeUnmount(() => requests.abort())
</script>

<template>
  <section class="authorization-panel" aria-labelledby="processing-authorization-title" :aria-busy="busy">
    <header>
      <h4 id="processing-authorization-title">外发授权 · {{ video.title }}</h4>
      <button class="link" type="button" @click="emit('close')">关闭授权面板</button>
    </header>
    <p v-if="error" class="feedback-error" role="alert">{{ error }}</p>
    <p v-if="feedback" class="feedback-success" role="status">{{ feedback }}</p>
    <template v-if="loaded">
      <p v-if="authorization">
        已授权 {{ authorization.services.map(service => service.toUpperCase()).join('、') }}
        处理{{ authorization.data_categories.map(category => categoryLabels[category]).join('、') }}。
        {{ authorization.valid_until ? `有效至 ${dateFormat.format(new Date(authorization.valid_until))}。` : '未设截止时间。' }}
        处理目的：{{ authorization.purpose }}
      </p>
      <p v-else>当前无有效授权。</p>
      <form @submit.prevent="submit">
        <fieldset :disabled="busy">
          <legend>本次外发范围</legend>
          <label><input v-model="allowLlm" type="checkbox"> 同时授权 LLM（默认仅 ASR）</label>
          <label><input v-model="categories" type="checkbox" value="audio"> 允许发送音频</label>
          <label><input v-model="categories" type="checkbox" value="subtitle_text"> 允许发送字幕文本</label>
          <label>处理目的 <input v-model="purpose" type="text" required maxlength="200"></label>
          <label>截止时间（本地时间，可选） <input v-model="expires" type="datetime-local"></label>
          <label>
            <input v-model="reviewed" type="checkbox" required>
            我已核对素材来源、授权与隐私要求、学校规定和接收服务条款。
          </label>
        </fieldset>
        <div class="authorization-actions">
          <button class="primary compact" type="submit"
                  :disabled="busy || !reviewed || !categories.length || !purpose.trim()">
            {{ authorization ? '更新授权' : '确认授权' }}
          </button>
          <button v-if="authorization" class="link" type="button" :disabled="busy" @click="revoke">撤销授权</button>
        </div>
      </form>
    </template>
    <p v-else-if="busy" role="status">正在读取外发授权…</p>
    <button v-else class="link" type="button" @click="readAuthorization">重新读取授权</button>
  </section>
</template>

<style scoped>
.authorization-panel { border: var(--border); border-radius: var(--radius); padding: var(--s4); background: var(--surface); }
header, .authorization-actions { display: flex; flex-wrap: wrap; gap: var(--s3); align-items: baseline; }
header { justify-content: space-between; }
h4 { margin: 0; overflow-wrap: anywhere; }
p { overflow-wrap: anywhere; }
fieldset { display: grid; gap: var(--s2); padding: var(--s3); border: var(--border); min-width: 0; }
input[type='text'], input[type='datetime-local'] { max-width: 100%; }
.authorization-actions { margin-block-start: var(--s3); }
.feedback-error { color: var(--error); }
.feedback-success { color: var(--success); }
</style>
