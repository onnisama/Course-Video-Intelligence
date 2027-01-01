<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import { recipientProblem } from '../generation'
import type { VideoGeneration } from '../videoGeneration'

const props = defineProps<{ generation: VideoGeneration; start: boolean }>()
const emit = defineEmits<{ cancel: []; done: [] }>()
const full = ref(true)
const expires = ref('')
const reviewed = ref(false)
const error = ref('')
const sending = defineModel<boolean>('sending', { required: true })
const busy = computed(() => props.generation.busy || sending.value)
const message = computed(() => error.value || props.generation.authorizationError ||
  (props.start ? props.generation.rejection : ''))
const platformNotice = computed(() => props.generation.scope && !props.generation.expired
  ? recipientProblem(props.generation.scope) : '')
const submitLabel = computed(() => {
  if (sending.value) return '正在提交…'
  if (!props.start) return '仅保存授权'
  return props.generation.attempt ? '确认授权并重试' : '确认授权并开始生成'
})

watch([full, expires], () => {
  reviewed.value = false
  error.value = ''
  props.generation.clearAuthorizationError()
})

async function submit() {
  if (busy.value || !reviewed.value) return
  const deadline = expires.value ? new Date(expires.value) : null
  if (deadline && !(deadline.getTime() > Date.now())) {
    error.value = '请设置晚于当前时间的截止时间，或清空该项。'
    return
  }
  sending.value = true
  error.value = ''
  const until = deadline?.toISOString() ?? null
  try {
    if (props.start) {
      await props.generation.authorizeAndStart(until)
      if (props.generation.attempt?.progress === 'processing' && !props.generation.error) emit('done')
    } else if (await props.generation.saveAuthorization(full.value, until)) {
      emit('done')
    }
  } finally {
    reviewed.value = false
    sending.value = false
  }
}
</script>

<template>
  <form class="authorization-panel" :aria-busy="busy" @submit.prevent="submit">
    <label v-if="!start" class="field">
      授权用途
      <select v-model="full" :disabled="busy">
        <option :value="true">生成字幕、章节和摘要</option>
        <option :value="false">仅语音识别</option>
      </select>
    </label>
    <p v-if="!full" class="hint">只保存语音识别授权，暂不生成字幕和章节。</p>
    <p v-if="platformNotice && !message" class="hint">{{ platformNotice }}</p>
    <p class="intro">原视频始终保留在本地课程存储中，仅向以下获准平台发送最小必要数据。</p>
    <ul class="recipients">
      <li>
        <div class="flow-tag">仅音频流</div>
        <span class="flow-arrow" aria-hidden="true">→</span>
        <span class="icon" aria-hidden="true">
          <svg viewBox="0 0 24 24">
            <path d="M3 10v4m4-9v14m5-17v20M17 6v12m4-8v4"/>
          </svg>
        </span>
        <div>
          <strong>阿里云百炼</strong>
          <p>用于语音识别（Fun-ASR），输出带时间戳字幕草稿。</p>
        </div>
      </li>
      <li v-if="full">
        <div class="flow-tag">编号字幕</div>
        <span class="flow-arrow" aria-hidden="true">→</span>
        <span class="icon" aria-hidden="true">
          <svg viewBox="0 0 24 24">
            <rect x="3" y="4" width="18" height="16" rx="3"/>
            <path d="M7 11h2m4 0h4M7 15h6m3 0h1"/>
          </svg>
        </span>
        <div>
          <strong>同济大学 AI 平台</strong>
          <p>由 DeepSeek 校正字幕、划分章节并生成章节摘要。</p>
        </div>
      </li>
    </ul>
    <details>
      <summary>授权期限<span>{{ expires ? '至 ' + expires.replace('T', ' ') : '不设截止时间' }}</span></summary>
      <label class="field">
        截止时间（本地时间，可选）
        <input v-model="expires" type="datetime-local" :disabled="busy">
      </label>
    </details>
    <label class="consent">
      <input v-model="reviewed" type="checkbox" required :disabled="busy">
      <span>我已核对素材来源与授权、隐私要求、学校规定及平台条款，同意上述平台按所列用途处理相应数据。</span>
    </label>
    <p v-if="message" class="error" role="alert">{{ message }}</p>
    <div class="buttons">
      <button class="secondary" type="button" :disabled="sending" @click="emit('cancel')">取消</button>
      <button class="primary" type="submit" :disabled="busy || !reviewed">{{ submitLabel }}</button>
    </div>
  </form>
</template>

<style scoped>
.authorization-panel { display: grid; gap: var(--s4); min-width: 0; }
.intro { color: var(--muted); }
.recipients {
  padding: 0 var(--s4);
  background: var(--canvas);
  box-shadow: inset 0 0 0 1px var(--rule);
  border-radius: var(--radius);
  list-style: none;
}
li { display: flex; align-items: center; gap: var(--s2); padding: var(--s4) 0; }
li + li { border-top: 1px solid var(--rule); }
li p { color: var(--muted); margin-top: 2px; font-size: var(--text-xs); line-height: 1.5; }
.flow-tag {
  flex: none;
  padding: 3px 7px;
  border-radius: var(--radius-sm);
  background: var(--paper);
  box-shadow: inset 0 0 0 1px var(--rule-strong);
  font-size: 0.72rem;
  font-weight: 600;
  color: var(--ink);
  white-space: nowrap;
}
.flow-arrow { flex: none; color: var(--subtle); font-weight: 600; }
.icon {
  flex: none;
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: var(--radius-sm);
  color: var(--accent);
  background: var(--accent-soft);
}
svg { width: 20px; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; }
summary { font-weight: 600; }
summary span { margin-inline-start: var(--s3); color: var(--muted); font-size: var(--text-xs); font-weight: normal; }
details .field { margin-top: var(--s3); }
.consent { display: flex; align-items: flex-start; gap: var(--s2); font-weight: 400; cursor: pointer; }
.consent input {
  width: 1rem;
  height: 1rem;
  min-height: 0;
  padding: 0;
  margin: .2rem 0 0;
  flex: none;
  accent-color: var(--accent);
}
.buttons { display: flex; gap: var(--s3); justify-content: flex-end; padding-top: var(--s1); }
.authorization-panel .error { margin: 0; }
@media (max-width: 400px) {
  .buttons { gap: var(--s2); }
  .buttons button { padding-inline: var(--s3); }
  .recipients { padding-inline: var(--s3); }
  li { gap: var(--s2); padding-block: var(--s3); }
}
</style>
