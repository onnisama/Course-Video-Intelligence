<script setup lang="ts">
import { computed, ref } from 'vue'
import { recipientProblem } from '../generation'
import type { VideoGeneration } from '../videoGeneration'

const props = defineProps<{ generation: VideoGeneration; publication: string; reviewAction: string; uploading: boolean }>()
const emit = defineEmits<{ authorize: []; manage: []; review: [] }>()
const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const confirmRevoke = ref(false)
const scopeLabel = computed(() => {
  const grant = props.generation.scope
  if (props.generation.expired) return '授权已过期'
  if (!grant) return '暂无有效授权'
  const notice = recipientProblem(grant)
  if (notice) return notice
  if (grant.purpose === 'subtitle_generation') return '仅语音识别 · 阿里云百炼'
  return props.generation.problem || '字幕、章节和摘要 · 阿里云百炼、同济大学 AI 平台'
})

async function revoke() {
  if (await props.generation.revokeAuthorization()) confirmRevoke.value = false
}
</script>

<template>
  <section class="generation" aria-label="生成字幕和章节">
    <header>
      <h3>字幕与章节</h3>
      <button class="link" type="button" :disabled="generation.busy" @click="generation.refresh()">刷新进度</button>
    </header>
    <div class="states" role="status">
      <span>生成进度 <span class="badge" :data-status="generation.attempt?.progress">{{ generation.progress }}</span></span>
      <span>发布状态 <strong>{{ publication }}</strong></span>
    </div>
    <p v-if="generation.checked" class="hint">
      <span v-if="generation.attempt">第 {{ generation.attempt.attempt_no }} 次生成 · </span>{{ generation.checked }} 更新
    </p>
    <p v-if="generation.reason" class="error">上次失败：{{ generation.reason }}</p>
    <p v-if="generation.error" class="error" role="alert">{{ generation.error }}</p>
    <p v-if="generation.rejection" class="guide" role="status">{{ generation.rejection }}</p>
    <div v-if="reviewAction">
      <button class="primary" type="button" :disabled="uploading || generation.authorizing" @click="emit('review')">{{ reviewAction }}</button>
    </div>
    <p v-else-if="generation.attempt?.progress === 'processing'" class="hint">
      生成完成后可在视频列表审核内容。关闭详情不会中断生成。
    </p>
    <div v-else-if="generation.allowed">
      <button class="primary" type="button" :disabled="generation.busy" @click="generation.submit()">
        {{ generation.action }}
      </button>
    </div>
    <div v-else-if="generation.needsAuthorization">
      <button class="primary" type="button" :disabled="generation.busy" @click="emit('authorize')">
        {{ generation.attempt ? '重新授权' : '生成字幕与章节' }}
      </button>
    </div>
    <section v-if="generation.status && generation.scopeLoaded" class="authorization" aria-label="外发授权">
      <h3>外发授权</h3>
      <p>{{ scopeLabel }}<span v-if="generation.scope && !generation.expired" class="hint">
        · {{ generation.scope.valid_until ? '有效至 ' + dateFormat.format(new Date(generation.scope.valid_until)) : '不设截止时间' }}
      </span></p>
      <template v-if="confirmRevoke && generation.scope">
        <p class="guide">撤销后将停止后续外发。再次生成时需重新授权。</p>
        <div class="controls">
          <button class="link" type="button" :disabled="generation.authorizing" @click="confirmRevoke = false">取消</button>
          <button class="link revoke" type="button" :disabled="generation.busy" @click="revoke">
            {{ generation.authorizing ? '正在撤销…' : '确认撤销' }}
          </button>
        </div>
      </template>
      <div v-else class="controls">
        <button v-if="generation.canManage" type="button" class="link"
                :disabled="generation.busy" @click="emit('manage')">管理授权</button>
        <button v-if="generation.scope && !generation.expired" type="button" class="link revoke"
                :disabled="generation.busy" @click="confirmRevoke = true">撤销授权</button>
      </div>
    </section>
    <p v-else-if="generation.busy" class="hint">正在核对进度与授权…</p>
  </section>
</template>

<style scoped>
.generation, .authorization { display: grid; gap: var(--s3); overflow-wrap: anywhere; }
.generation { margin-top: var(--s5); }
.authorization { border-top: var(--border); padding-block-start: var(--s5); margin-top: var(--s2); }
header, .states, .controls { display: flex; align-items: center; flex-wrap: wrap; gap: var(--s3) var(--s6); }
header { justify-content: space-between; }
.link { min-height: 36px; }
.states { color: var(--muted); }
.states strong { color: var(--ink); }
.badge, strong { margin-inline-start: var(--s1); }
.guide { color: var(--warning); }
.generation .error { margin: 0; }
.revoke { color: var(--error); }
</style>
