<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  ApiError, confirmProcessingAuthorization, getProcessingAuthorization, revokeProcessingAuthorization,
  type CourseVideo, type ProcessingAuthorization, type ProcessingAuthorizationInput, type ProcessingPurpose,
} from '../api'

const props = defineProps<{ video: CourseVideo; checking: boolean }>()
const emit = defineEmits<{ sessionExpired: []; accessDenied: [] }>()
const requests = new AbortController()
const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const categoryLabels = { audio: '音频', subtitle_text: '字幕文本' }
const recipientLabels: Record<string, string> = {
  bailian: '阿里云百炼',
  tongji: '同济大学 AI 平台（DeepSeek）',
}
const allowedRecipients: Record<'asr' | 'llm', string> = {
  asr: 'bailian',
  llm: 'tongji',
}
const purposeLabels: Record<ProcessingPurpose, string> = {
  subtitle_generation: '仅生成字幕',
  subtitle_and_chapter_generation: '生成字幕、章节和摘要',
}
const authorization = defineModel<ProcessingAuthorization | null>({ required: true })
const busy = ref(false)
const loaded = ref(false)
const error = ref('')
const feedback = ref('')
const allowLlm = ref(false)
const allowBailianAsr = ref(false)
const allowTongjiLlm = ref(false)
const categories = ref<ProcessingAuthorizationInput['data_categories']>([])
const purpose = ref<ProcessingPurpose | ''>('')
const expires = ref('')
const reviewed = ref(false)
const scopeError = computed(() => {
  if (!categories.value.includes('audio')) return '授权 ASR 时须允许发送音频。'
  if (!allowBailianAsr.value) return '请确认同意将音频发送至阿里云百炼（Fun-ASR）。'
  if (allowLlm.value && !categories.value.includes('subtitle_text')) return '授权 LLM 时须允许发送字幕文本。'
  if (allowLlm.value && !allowTongjiLlm.value) return '请确认同意将字幕文本发送至同济大学 AI 平台（DeepSeek）。'
  return ''
})
const hasValidRecipients = computed(() => {
  const record = authorization.value
  if (!record?.recipients) return false
  return record.services.every(service => record.recipients?.[service] === allowedRecipients[service])
})
const savedRecipients = computed(() => {
  const record = authorization.value
  if (!record?.recipients) return ''
  return record.services
    .map(service => {
      const platform = record.recipients?.[service]
      if (!platform) return ''
      return `${service.toUpperCase()}：${recipientLabels[platform] ?? platform}`
    })
    .filter(Boolean)
    .join('，')
})
const savedPurpose = computed(() => {
  const value = authorization.value?.purpose
  return Object.entries(purposeLabels).find(([code]) => code === value)?.[1]
})

function showError(failure: unknown): void {
  if (requests.signal.aborted) return
  if (failure instanceof ApiError) {
    if (failure.status === 401) {
      emit('sessionExpired')
      return
    }
    if (failure.status === 403 && failure.code === 'ORIGIN_FORBIDDEN') {
      error.value = '请求来源校验失败，请从系统入口重新打开页面。'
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

defineExpose({ busy })
watch(() => props.checking, checking => {
  if (checking) feedback.value = error.value = ''
})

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
  if (props.checking || busy.value || !loaded.value || !reviewed.value || scopeError.value || !purpose.value) return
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
      recipients: allowLlm.value ? { asr: 'bailian', llm: 'tongji' } : { asr: 'bailian' },
      purpose: purpose.value,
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
  if (props.checking || busy.value || !authorization.value) return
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
    <h4 id="processing-authorization-title">外发授权</h4>
    <p v-if="error" class="feedback-error" role="alert">{{ error }}</p>
    <p v-if="feedback" class="feedback-success" role="status">{{ feedback }}</p>
    <template v-if="loaded">
      <p v-if="authorization">
        已授权 {{ authorization.services.map(service => service.toUpperCase()).join('、') }}
        处理{{ authorization.data_categories.map(category => categoryLabels[category]).join('、') }}。
        <template v-if="savedRecipients">接收平台：{{ savedRecipients }}。</template>
        {{ authorization.valid_until ? `有效至 ${dateFormat.format(new Date(authorization.valid_until))}。` : '未设截止时间。' }}
        处理目的：{{ savedPurpose ?? authorization.purpose }}
      </p>
      <p v-if="authorization && !hasValidRecipients">旧授权未确认接收平台，需重新确认后才能用于外发。</p>
      <p v-if="authorization && !savedPurpose">旧授权用途需重新确认后才能用于外发。</p>
      <p v-if="!authorization">当前无有效授权。</p>
      <form @submit.prevent="submit">
        <fieldset :disabled="busy || checking">
          <legend>本次外发范围</legend>
          <label class="checkbox-row"><input v-model="allowLlm" type="checkbox"> 同时授权 LLM（默认仅 ASR）</label>
          <label class="checkbox-row"><input v-model="categories" type="checkbox" value="audio"> 允许发送音频</label>
          <label class="checkbox-row"><input v-model="categories" type="checkbox" value="subtitle_text"> 允许发送字幕文本</label>
          <label class="checkbox-row"><input v-model="allowBailianAsr" type="checkbox"> 同意将音频发送至阿里云百炼（Fun-ASR）进行语音识别</label>
          <label v-if="allowLlm" class="checkbox-row"><input v-model="allowTongjiLlm" type="checkbox"> 同意将字幕文本发送至同济大学 AI 平台（DeepSeek）校正并生成章节摘要</label>
          <p v-if="scopeError" class="scope-hint" role="status">{{ scopeError }}</p>
          <label class="field">
            处理目的
            <select v-model="purpose" required>
              <option value="" disabled>选择处理目的</option>
              <option v-for="(label, code) in purposeLabels" :key="code" :value="code">{{ label }}</option>
            </select>
          </label>
          <label>截止时间（本地时间，可选） <input v-model="expires" type="datetime-local"></label>
          <label class="checkbox-row">
            <input v-model="reviewed" type="checkbox" required>
            <span>我已核对素材来源、授权与隐私要求、学校规定和接收服务条款。</span>
          </label>
        </fieldset>
        <div class="authorization-actions">
          <button class="primary compact" type="submit"
                  :disabled="busy || checking || !reviewed || !!scopeError || !purpose">
            {{ authorization ? '更新授权' : '确认授权' }}
          </button>
          <button v-if="authorization" class="link" type="button" :disabled="busy || checking" @click="revoke">撤销授权</button>
        </div>
      </form>
    </template>
    <p v-else-if="busy" role="status">正在读取外发授权…</p>
    <button v-else class="link" type="button" @click="readAuthorization">重新读取授权</button>
  </section>
</template>

<style scoped>
.authorization-panel { border: var(--border); border-radius: var(--radius); padding: var(--s4); background: var(--surface); }
.authorization-actions { display: flex; flex-wrap: wrap; gap: var(--s3); align-items: baseline; }
h4 { margin: 0; overflow-wrap: anywhere; }
p { overflow-wrap: anywhere; }
fieldset { display: grid; gap: var(--s2); padding: var(--s3); border: var(--border); min-width: 0; }
input[type='datetime-local'] { max-width: 100%; }
.checkbox-row { display: flex; align-items: flex-start; gap: var(--s2); }
.checkbox-row input { width: 1rem; height: 1rem; min-height: 0; margin: .18rem 0 0; padding: 0; flex: none; }
.scope-hint { color: var(--muted); font-size: var(--text-sm); }
.authorization-actions { margin-block-start: var(--s3); }
.feedback-error { color: var(--error); }
.feedback-success { color: var(--success); }
</style>
