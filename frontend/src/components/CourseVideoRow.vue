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
  if (generation?.authorizing) {
    // 关闭抽屉不会撤回已发送的授权变更，等写入完成后再判断能否生成。
    generation.uncertain()
    generation.invalidate()
  }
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
          <button v-if="nextAction" class="link next" type="button"
                  :disabled="reviewAction ? uploading : generation?.busy && !progressOnly"
                  :aria-label="nextAction + '：' + video.title"
                  :aria-haspopup="!reviewAction && (progressOnly || generation?.needsAuthorization) ? 'dialog' : undefined"
                  @click="proceed">{{ nextAction }}</button>
          <span v-else-if="!teacher" class="hint">尚不可审核</span>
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
                @cancel="sending && $event.preventDefault()">
          <header>
            <h2 :id="'video-detail-' + video.id" tabindex="-1">{{ panelTitle }}</h2>
            <button class="link" type="button" autofocus :disabled="sending" @click="drawer?.close()">关闭</button>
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
.video-row > * { border-top: var(--border); padding: var(--s3) var(--s5); }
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
}
.badge { border-radius: var(--pill); padding-inline: var(--s3); }
.badge::before {
  content: '';
  display: inline-block;
  width: 6px;
  height: 6px;
  border-radius: var(--pill);
  background: currentColor;
  margin-right: 6px;
  vertical-align: .15em;
}
.name { text-align: start; }
.title-block { min-width: 0; }
.reason, .notice { font-weight: 400; font-size: var(--text-xs); margin-top: var(--s1); overflow-wrap: anywhere; }
.reason { color: var(--error); }
.notice { color: var(--warning); }
.date { color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
.mobile-label { display: none; }
.video-actions { gap: var(--s4); justify-content: flex-end; flex-wrap: wrap; }
.next { margin-inline-end: auto; }
.next:enabled:hover { color: var(--accent-hover); }
.video-actions button { min-height: 36px; white-space: nowrap; }
.more { gap: var(--s1); color: var(--muted); font-weight: 500; }
.more:hover { color: var(--accent); }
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
  border-left: var(--border);
  background: var(--paper);
  color: var(--ink);
  overflow: auto;
  overscroll-behavior: contain;
}
dialog.compact {
  inset: 0;
  margin: auto;
  width: min(calc(100% - var(--s6)), 548px);
  height: fit-content;
  max-height: calc(100dvh - var(--s6));
  padding-bottom: var(--s6);
  border: var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow);
}
.compact .video-name { font-size: var(--text-base); margin: 0 0 var(--s2); }
.compact header { border-bottom: var(--border); padding-bottom: var(--s2); }
.compact .error { margin: var(--s4) 0; }
dialog::backdrop { background: color-mix(in srgb, var(--ink) 36%, transparent); }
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
