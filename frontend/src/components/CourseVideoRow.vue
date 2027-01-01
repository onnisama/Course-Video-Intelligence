<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import type { CourseVideo, VideoStatus } from '../api'
import { createVideoGeneration, type createGenerationQueue } from '../videoGeneration'
import ProcessingAuthorizationPanel from './ProcessingAuthorizationPanel.vue'
import VideoGenerationActions from './VideoGenerationActions.vue'

const props = defineProps<{
  video: CourseVideo
  teacher: boolean
  uploading: boolean
  enqueue: ReturnType<typeof createGenerationQueue>
}>()
const emit = defineEmits<{ review: [video: CourseVideo]; sessionExpired: []; accessDenied: [] }>()

const STATUS_LABELS: Record<VideoStatus, string> = {
  draft: '草稿',
  pending_review: '待审核',
  published: '已发布',
}
const uploadTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const uploadDate = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' })

const row = ref<HTMLTableSectionElement>()
const drawer = ref<HTMLDialogElement>()
type Panel = 'details' | 'authorize' | 'manage'
const panel = ref<Panel>()
const sending = ref(false)
const panelTitle = computed(() => {
  if (panel.value === 'manage') return '管理外发授权'
  if (panel.value === 'details') return '视频详情'
  return generation?.attempt ? '授权后用原视频重试' : '生成字幕与章节'
})
const generation = props.teacher ? createVideoGeneration(props.video, {
  enqueue: props.enqueue,
  sessionExpired: () => emit('sessionExpired'),
  accessDenied: () => emit('accessDenied'),
}) : null
const blockClose = computed(() => sending.value || generation?.authorizing)
const publication = computed(() => generation?.publication ?? props.video.status)
const reviewAction = computed(() => {
  if (publication.value === 'published') return '查看视频'
  if (publication.value === 'pending_review') return props.teacher ? '审核内容' : '校对内容'
  return ''
})
const nextAction = computed(() => {
  if (reviewAction.value) return reviewAction.value
  if (!generation) return ''
  if (generation.error) return '重新查询'
  if (generation.attempt?.progress === 'processing') return '查看进度'
  if (generation.needsAuthorization && generation.attempt) return '重新授权'
  return generation.allowed || generation.needsAuthorization ? generation.action : ''
})
const progressOnly = computed(() => nextAction.value === '查看进度')
const pipelineStage = computed(() => {
  if (publication.value === 'published') return 4
  if (publication.value === 'pending_review') return 3
  if (generation?.attempt?.progress === 'processing') return 2
  return 1
})
let observer: IntersectionObserver | undefined

onMounted(() => {
  if (!generation || !row.value) return
  observer = new IntersectionObserver(entries => {
    generation.setVisible(entries[entries.length - 1].isIntersecting)
  }, { rootMargin: '48px 0px' })
  observer.observe(row.value)
})
watch(() => props.video, () => generation?.invalidate())
onBeforeUnmount(() => {
  observer?.disconnect()
  generation?.dispose()
})

async function openPanel(target: Panel) {
  const opening = !panel.value
  panel.value = target
  if (opening) generation?.setOpen(true)
  await nextTick()
  if (opening) drawer.value?.showModal()
  else drawer.value?.querySelector('h2')?.focus()
  drawer.value?.scrollTo(0, 0)
}

function review() {
  drawer.value?.close()
  emit('review', { ...props.video, status: publication.value })
}

function proceed() {
  if (reviewAction.value) review()
  else if (generation?.error) void generation.refresh()
  else if (progressOnly.value) void openPanel('details')
  else if (generation?.needsAuthorization) void openPanel('authorize')
  else void generation?.submit()
}

function closeDetails() {
  panel.value = undefined
  generation?.setOpen(false)
  if (document.activeElement === document.body) row.value?.querySelector<HTMLButtonElement>('.video-actions button:enabled')?.focus()
}
</script>

<template>
  <tbody ref="row">
    <tr class="video-row" :class="{ teacher }">
      <th scope="row" class="name">
        <div class="video-title">
          <span class="video-icon" aria-hidden="true">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                 stroke-linejoin="round" stroke-width="1.7">
              <rect x="2" y="4" width="20" height="16" rx="3"/>
              <path d="M10 8.5v7l5.5-3.5z" fill="currentColor" stroke-width="1"/>
            </svg>
          </span>
          <div class="title-block">
            <span class="title-text">{{ video.title }}</span>
            <span v-if="teacher" class="mini-pipeline" :aria-label="`当前处于第 ${pipelineStage} 阶段（共 4 阶段）`">
              <i :class="{ done: pipelineStage >= 1, current: pipelineStage === 1 }"></i>
              <i :class="{ done: pipelineStage >= 2, current: pipelineStage === 2, pulse: generation?.attempt?.progress === 'processing' }"></i>
              <i :class="{ done: pipelineStage >= 3, current: pipelineStage === 3 }"></i>
              <i :class="{ done: pipelineStage >= 4, current: pipelineStage === 4 }"></i>
              <span class="pipe-text">
                {{ pipelineStage === 4 ? '已发布' : pipelineStage === 3 ? '待人工审核' : pipelineStage === 2 ? 'AI 生成中' : '草稿待处理' }}
              </span>
            </span>
            <p v-if="generation?.reason" class="reason">上次失败：{{ generation.reason }}</p>
            <p v-if="generation?.error" class="reason" role="status">{{ generation.error }}</p>
            <p v-else-if="generation?.needsAuthorization && (generation.scope || generation.rejection)" class="notice"
               role="status">{{ generation.problem }}</p>
          </div>
        </div>
      </th>
      <td class="date"><time :datetime="video.uploadedAt">{{ uploadDate.format(new Date(video.uploadedAt)) }}</time></td>
      <td v-if="generation" class="progress">
        <span class="mobile-label">生成</span>
        <span class="badge" :data-status="generation.attempt?.progress" role="status">{{ generation.progress }}</span>
      </td>
      <td class="status">
        <span v-if="generation" class="mobile-label">发布</span>
        <span class="badge" :data-status="publication">{{ STATUS_LABELS[publication] }}</span>
      </td>
      <td class="actions">
        <div class="video-actions">
          <button v-if="nextAction" class="next next-pill" type="button"
                  :disabled="reviewAction ? uploading : generation?.busy && !progressOnly"
                  :aria-label="nextAction + '：' + video.title"
                  :aria-haspopup="!reviewAction && (progressOnly || generation?.needsAuthorization) ? 'dialog' : undefined"
                  @click="proceed">{{ nextAction }}</button>
          <span v-else-if="!teacher" class="hint">{{ publication === 'draft' ? '待教师启动生成' : '尚不可审核' }}</span>
          <button v-if="!progressOnly" class="link more" type="button" :aria-label="'视频详情：' + video.title"
                  aria-haspopup="dialog" @click="openPanel('details')">
            详情
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor"
                 stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="m6 4 4 4-4 4"/>
            </svg>
          </button>
        </div>
        <dialog v-if="panel" ref="drawer" :class="{ compact: panel !== 'details' }"
                :aria-labelledby="'video-detail-' + video.id" @close="closeDetails"
                @cancel="blockClose && $event.preventDefault()">
          <header>
            <h2 :id="'video-detail-' + video.id" tabindex="-1">{{ panelTitle }}</h2>
            <button class="link" type="button" autofocus :disabled="blockClose" @click="drawer?.close()">关闭</button>
          </header>
          <h3 class="video-name">{{ video.title }}</h3>
          <template v-if="panel === 'details'">
            <dl>
              <dt>原文件名</dt><dd>{{ video.originalFilename }}</dd>
              <dt>上传时间</dt><dd><time :datetime="video.uploadedAt">{{ uploadTime.format(new Date(video.uploadedAt)) }}</time></dd>
              <template v-if="!generation"><dt>发布状态</dt><dd>{{ STATUS_LABELS[publication] }}</dd></template>
            </dl>
            <VideoGenerationActions v-if="generation" :generation="generation" :publication="STATUS_LABELS[publication]"
                :review-action="reviewAction" :uploading="uploading" @review="review"
                @authorize="openPanel('authorize')" @manage="openPanel('manage')" />
          </template>
          <template v-else-if="generation">
            <template v-if="!sending && (generation.error || (panel === 'authorize' && !generation.needsAuthorization))">
              <p class="error" role="alert">{{ generation.error || '任务或授权已变化，请先查看当前状态。' }}</p>
              <button class="secondary" type="button" @click="openPanel('details')">查看详情</button>
            </template>
            <ProcessingAuthorizationPanel v-else v-model:sending="sending" :generation="generation"
                :start="panel === 'authorize'" @cancel="drawer?.close()"
                @done="panel === 'manage' ? openPanel('details') : drawer?.close()" />
          </template>
        </dialog>
      </td>
    </tr>
  </tbody>
</template>

<style scoped>
.video-row > * { border-top: 1px solid var(--rule); padding: 13px var(--s5); transition: background-color var(--dur-fast) var(--ease-out); }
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
  font-size: var(--text-sm);
}
.mini-pipeline {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  margin-top: 4px;
}
.mini-pipeline i {
  width: 14px;
  height: 3px;
  border-radius: 2px;
  background: var(--surface-hover);
}
.mini-pipeline i.done { background: var(--accent); }
.mini-pipeline i.pulse { animation: pipe-pulse 1.2s ease-in-out infinite; }
.pipe-text {
  margin-left: 6px;
  font-size: 0.72rem;
  font-weight: 500;
  color: var(--subtle);
}
@keyframes pipe-pulse {
  50% { opacity: .4; }
}
.badge { border-radius: var(--pill); padding-inline: var(--s3); }
.badge::before {
  content: '';
  display: inline-block;
  width: 6px;
  height: 6px;
  border-radius: var(--pill);
  background: currentColor;
  flex: none;
}
.name { text-align: start; }
.title-block { min-width: 0; }
.reason, .notice { font-weight: 400; font-size: var(--text-xs); margin-top: var(--s1); overflow-wrap: anywhere; }
.reason { color: var(--error); }
.notice { color: var(--warning); }
.date { color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; font-family: var(--mono); font-size: var(--text-xs); }
.mobile-label { display: none; }
.video-actions { gap: var(--s3); justify-content: flex-end; flex-wrap: wrap; }
.next { margin-inline-end: auto; }
.next-pill {
  min-height: 32px;
  padding: 0 11px;
  border-radius: var(--pill);
  background: var(--accent-soft);
  color: var(--accent);
  box-shadow: inset 0 0 0 1px var(--accent-border);
  font-size: var(--text-xs);
  font-weight: 600;
  transition: background-color var(--dur-fast) var(--ease-out), color var(--dur-fast) var(--ease-out), box-shadow var(--dur-fast) var(--ease-out);
}
.next-pill:enabled:hover {
  background: var(--accent);
  color: var(--paper);
  box-shadow: none;
}
.video-actions button { min-height: 32px; white-space: nowrap; }
.more { gap: var(--s1); color: var(--muted); font-weight: 500; }
.more:hover { color: var(--ink); }
dialog {
  position: fixed;
  inset: 0 0 0 auto;
  margin: 0;
  width: min(100%, 510px);
  max-width: 100%;
  height: 100dvh;
  max-height: 100dvh;
  padding: var(--s5) var(--s6) var(--s8);
  border: none;
  border-left: 1px solid var(--rule);
  background: var(--paper);
  color: var(--ink);
  box-shadow: var(--shadow-popover);
  overflow: auto;
  overscroll-behavior: contain;
}
dialog.compact {
  inset: 0;
  margin: auto;
  width: min(calc(100% - var(--s6)), 556px);
  height: fit-content;
  max-height: calc(100dvh - var(--s6));
  padding-bottom: var(--s6);
  border: none;
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-popover);
}
.compact .video-name { font-size: var(--text-base); margin: 0 0 var(--s2); }
.compact header { border-bottom: 1px solid var(--rule); padding-bottom: var(--s2); }
.compact .error { margin: var(--s4) 0; }
dialog::backdrop {
  background: rgba(11, 15, 25, 0.44);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}
header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--s4);
  position: sticky;
  top: calc(-1 * var(--s5));
  z-index: 1;
  background: var(--paper);
}
header button { min-height: var(--control-height); }
h3 { margin-bottom: var(--s3); }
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
  .video-row > * { padding-inline: var(--s3); }
  .video-actions { gap: var(--s2); }
  .badge { padding-inline: var(--s2); }
}
@media (max-width: 800px) {
  .video-row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    padding: var(--s4) var(--s4) var(--s1);
    gap: var(--s3) var(--s2);
  }
  .video-row > * { border: 0; padding: 0; }
  .video-row:is(:hover, :focus-within) { background: none; }
  .name, .actions { grid-column: 1 / -1; }
  .video-title { gap: var(--s2); }
  .video-icon { width: 32px; height: 32px; }
  .teacher .date { display: none; }
  .mobile-label { display: inline; margin-right: var(--s1); }
  .date, .mobile-label { color: var(--muted); font-size: var(--text-xs); }
  .date::before { content: '上传于 '; }
  .video-actions { justify-content: flex-start; gap: 0 var(--s3); border-top: var(--border); }
  .video-actions button { min-height: var(--control-height); }
  .more { margin-left: auto; }
  dialog { padding: var(--s4); }
  header { top: calc(-1 * var(--s4)); }
  dl { gap: var(--s2); padding: var(--s3); }
}
</style>
