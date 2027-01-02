<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { CourseVideo } from '../api'
import {
  buildWebVtt,
  findActiveCaptionText,
  getPublishBlockReason,
  hasShowingCaptionTrack,
  isVideoInFullscreen,
  isVideoInPictureInPicture,
  loadCcEnabled,
  reconcileNativeTrackChange,
  resolveNativeTrackMode,
  saveCcEnabled,
  syncVideoCaptionTracks,
} from '../learningHelpers'
import { canSeek, shortcutAllowed, timecode } from '../review'
import { entryId, type Entry, type Kind } from '../reviewApi'
import { computeReviewProgress, nudgeTimestamp } from '../timelineVisuals'
import { useReview } from '../useReview'
import ReviewTimeline from './ReviewTimeline.vue'

const props = defineProps<{
  video: CourseVideo
  teacher: boolean
  focusTarget?: { targetType: Kind; targetId: string } | null
}>()
const emit = defineEmits<{ close: []; accessDenied: []; sessionExpired: []; missing: [] }>()
const {
  beforeUnload, dispose, checkAccess, historyStale, switchTo,
  book, preview, kind, rows, selected, original, draft, current, dirty, invalid, pending,
  loading, saving, busy, locked, message, error, published, canLeave, refresh, edit, startLatest, clearEditor,
  save, confirmItems, submit, publish,
} = useReview(props.video, () => props.teacher, reason => {
  if (reason === 'expired') emit('sessionExpired')
  else if (reason === 'denied') emit('accessDenied')
  else emit('missing')
})
defineExpose({ canLeave, saving })
const heading = ref<HTMLElement>()
const expandedTitle = ref(false)
const player = ref<HTMLVideoElement>()
const editor = ref<HTMLElement>()
const timelineRef = ref<InstanceType<typeof ReviewTimeline>>()
const focusHandled = ref(false)
const time = ref(0)
const waitingFor = ref<string>()
const mediaError = ref('')
function safeStorage(): Storage | null {
  try {
    return globalThis.localStorage ?? null
  } catch {
    return null
  }
}
const ccEnabled = ref(loadCcEnabled(safeStorage()))
const nativeCaptionActive = ref(false)
let preferNativeTrack = false
let wasNativeShowing = false
const captionTrackUrl = ref('')
const activeCaptionText = computed(() => findActiveCaptionText(book.value?.subtitles ?? [], time.value))

function syncReviewCaptionTracks() {
  const el = player.value
  const doc = typeof document === 'undefined' ? null : document
  const isFullscreen = isVideoInFullscreen(el, doc)
  const isPictureInPicture = isVideoInPictureInPicture(el, doc)
  const mode = resolveNativeTrackMode({
    ccEnabled: ccEnabled.value,
    isFullscreen,
    isPictureInPicture,
    preferNativeTrack,
  })
  wasNativeShowing = Boolean(el) && mode === 'showing'
  nativeCaptionActive.value = isFullscreen || isPictureInPicture || (Boolean(el) && mode === 'showing')
  syncVideoCaptionTracks(el, mode)
}

function handleNativeTextTrackChange() {
  const el = player.value
  if (!el) return
  const doc = typeof document === 'undefined' ? null : document
  const next = reconcileNativeTrackChange({
    ccEnabled: ccEnabled.value,
    isFullscreen: isVideoInFullscreen(el, doc),
    isPictureInPicture: isVideoInPictureInPicture(el, doc),
    preferNativeTrack,
    wasNativeShowing,
    nowShowing: hasShowingCaptionTrack(el),
  })
  preferNativeTrack = next.preferNativeTrack
  wasNativeShowing = next.wasNativeShowing
  nativeCaptionActive.value = next.nativeCaptionActive
  if (next.ccEnabled !== ccEnabled.value) {
    ccEnabled.value = next.ccEnabled
    saveCcEnabled(safeStorage(), next.ccEnabled)
  }
}

function revokeCaptionTrack() {
  if (captionTrackUrl.value) {
    URL.revokeObjectURL(captionTrackUrl.value)
    captionTrackUrl.value = ''
  }
}

function toggleCc() {
  preferNativeTrack = false
  ccEnabled.value = !ccEnabled.value
  saveCcEnabled(safeStorage(), ccEnabled.value)
  syncReviewCaptionTracks()
}

watch(
  () => book.value?.subtitles,
  (items) => {
    revokeCaptionTrack()
    if (items?.length && typeof URL.createObjectURL === 'function') {
      const vtt = buildWebVtt(items)
      captionTrackUrl.value = URL.createObjectURL(new Blob([vtt], { type: 'text/vtt' }))
    }
  },
  { immediate: true, deep: true },
)
const subtitle = computed(() => kind.value === 'subtitle_segment')
const label = computed(() => subtitle.value ? '字幕' : '章节')
const ready = computed(() => Boolean(book.value && book.value.subtitles.length && book.value.chapters.length))
const publishBlockReason = computed(() => {
  if (!book.value || published.value || !props.teacher) return ''
  return getPublishBlockReason({
    locked: locked.value,
    editing: !!original.value,
    ready: ready.value,
    unconfirmedSubtitles: book.value.unconfirmed.subtitle_segment,
    unconfirmedChapters: book.value.unconfirmed.chapter,
  })
})
const otherTabPending = computed<Kind | null>(() => {
  if (!book.value || published.value || !props.teacher || original.value) return null
  if (kind.value === 'subtitle_segment' && book.value.unconfirmed.subtitle_segment === 0 && book.value.unconfirmed.chapter > 0) {
    return 'chapter'
  }
  if (kind.value === 'chapter' && book.value.unconfirmed.chapter === 0 && book.value.unconfirmed.subtitle_segment > 0) {
    return 'subtitle_segment'
  }
  return null
})
const reviewProgress = computed(() => {
  if (!book.value) return null
  return computeReviewProgress(
    book.value.subtitles.length,
    book.value.unconfirmed.subtitle_segment,
    book.value.chapters.length,
    book.value.unconfirmed.chapter,
  )
})
const auditionEnd = ref<number | null>(null)
const draftStartPreview = computed(() => {
  const n = Number(draft.value?.start)
  return draft.value?.start.trim() && Number.isFinite(n) && n >= 0 ? timecode(n) : '—'
})
const draftEndPreview = computed(() => {
  const n = Number(draft.value?.end)
  return draft.value?.end.trim() && Number.isFinite(n) && n >= 0 ? timecode(n) : '—'
})
const actions = { edit: '修订', confirm: '确认', publish: '发布' }
const date = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' })

function stopAudition() {
  auditionEnd.value = null
}

function captureTime(edge: 'start' | 'end') {
  if (!draft.value || !book.value) return
  draft.value[edge] = nudgeTimestamp(time.value, 0, book.value.video.duration_seconds)
}

function nudgeTime(edge: 'start' | 'end', delta: number) {
  if (!draft.value || !book.value) return
  draft.value[edge] = nudgeTimestamp(draft.value[edge], delta, book.value.video.duration_seconds)
}

function auditionClip() {
  const el = player.value
  if (!el || !draft.value || !book.value) return
  const start = Number(draft.value.start)
  const end = Number(draft.value.end)
  if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end <= start) return
  if (el.readyState < 1 || !canSeek(start, el.duration)) {
    mediaError.value = '请等待预览加载完成后再试听。'
    return
  }
  mediaError.value = ''
  auditionEnd.value = Math.min(end, el.duration)
  el.currentTime = start
  time.value = start
  void el.play().catch(() => {
    stopAudition()
    mediaError.value = '试听播放失败，请检查预览。'
  })
}

function seek(id: string) {
  const item = rows.value.find(row => entryId(row) === id)
  const el = player.value
  waitingFor.value = undefined
  if (!el || !book.value || !item) return
  if (!canSeek(item.start_seconds, book.value.video.duration_seconds)) {
    mediaError.value = '该时间超出视频范围，已保留原位置。'
  } else if (el.readyState < 1) {
    waitingFor.value = id
  } else if (canSeek(item.start_seconds, el.duration)) {
    mediaError.value = ''
    el.currentTime = item.start_seconds
    time.value = el.currentTime
  } else mediaError.value = '预览时长不足，请核对原视频。'
}

function updateTime() {
  const el = player.value
  time.value = el?.currentTime ?? 0
  if (auditionEnd.value !== null && el && time.value >= auditionEnd.value) {
    el.pause()
    stopAudition()
  }
}

async function openEditor(item: Entry) {
  stopAudition()
  edit(item)
  if (!original.value || entryId(original.value) !== entryId(item)) return
  await nextTick()
  editor.value?.querySelector<HTMLElement>('textarea,input')?.focus()
}

async function saveAndNext() {
  if (!original.value || !pending.value || locked.value) return
  const currentId = entryId(original.value)
  const listBefore = rows.value
  const currentIdx = listBefore.findIndex(item => entryId(item) === currentId)
  await save()
  if (original.value || error.value || !book.value || published.value) return
  const updatedList = rows.value
  const nextPending = updatedList.slice(currentIdx + 1).find(item => item.confirmation === 'pending')
    ?? updatedList.find(item => item.confirmation === 'pending' && entryId(item) !== currentId)
  if (!nextPending) {
    message.value = '本组已无其他未确认条目。'
    return
  }
  const nextId = entryId(nextPending)
  seek(nextId)
  await timelineRef.value?.scrollToEntry(nextId)
  await openEditor(nextPending)
}

function handleEditorKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && !busy.value) {
    event.preventDefault()
    if (canLeave()) {
      stopAudition()
      clearEditor()
    }
    return
  }
  if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && pending.value && !locked.value) {
    event.preventDefault()
    void save()
  }
}

watch(book, async (loaded) => {
  if (!loaded || focusHandled.value || !props.focusTarget) return
  focusHandled.value = true
  const { targetType, targetId } = props.focusTarget
  if (kind.value !== targetType) switchTo(targetType)
  await nextTick()
  const found = (targetType === 'subtitle_segment' ? loaded.subtitles : loaded.chapters)
    .find(item => entryId(item) === targetId)
  if (!found) {
    error.value = '学生反馈关联的条目已变更或删除，请核对当前列表。'
    return
  }
  seek(targetId)
  await timelineRef.value?.scrollToEntry(targetId)
  await openEditor(found)
  message.value = '已定位到学生反馈条目，核对后可保存修改。'
})

function keydown(event: KeyboardEvent) {
  const el = player.value
  if (!el || !shortcutAllowed(event)) return
  event.preventDefault()
  if (el.paused) void el.play().catch(() => { mediaError.value = '播放失败，请检查预览。' })
  else el.pause()
}

function failedMedia() {
  if (!player.value?.hasAttribute('src')) return
  mediaError.value = '视频预览失败，请重新加载。'
  // 媒体元素不暴露 HTTP 状态。重新验权，撤权时同时清除审核稿和输入。
  void checkAccess()
}

watch(player, (next, _prev, onCleanup) => {
  const tracks = next?.textTracks
  if (tracks && typeof tracks.addEventListener === 'function') {
    tracks.addEventListener('change', handleNativeTextTrackChange)
    onCleanup(() => tracks.removeEventListener('change', handleNativeTextTrackChange))
  }
}, { immediate: true })

watch([player, ccEnabled, captionTrackUrl], () => {
  void nextTick(syncReviewCaptionTracks)
}, { immediate: true })

onMounted(() => {
  heading.value?.focus({ preventScroll: true })
  window.scrollTo(0, 0)
  window.addEventListener('keydown', keydown)
  window.addEventListener('beforeunload', beforeUnload)
  document.addEventListener('fullscreenchange', syncReviewCaptionTracks)
  document.addEventListener('webkitfullscreenchange', syncReviewCaptionTracks)
  void refresh()
})
onBeforeUnmount(() => {
  stopAudition()
  revokeCaptionTrack()
  dispose()
  window.removeEventListener('beforeunload', beforeUnload)
  document.removeEventListener('fullscreenchange', syncReviewCaptionTracks)
  document.removeEventListener('webkitfullscreenchange', syncReviewCaptionTracks)
  const el = player.value
  if (el) {
    el.pause()
    el.removeAttribute('src')
    el.load()
  }
  window.removeEventListener('keydown', keydown)
})
</script>

<template>
  <section :class="{ feedback: message || error }" class="review" aria-labelledby="review-heading">
    <header class="titlebar">
      <button type="button" class="link" :disabled="saving" @click="canLeave() && emit('close')">‹ 视频列表</button>
      <h1 id="review-heading" ref="heading" tabindex="-1">
        <button v-if="video.title.length > 14" class="title-toggle" type="button" :aria-expanded="expandedTitle"
          :title="video.title" @click="expandedTitle = !expandedTitle">
          <span>{{ video.title }}</span>
          <span class="link">{{ expandedTitle ? '收起' : '展开' }}</span>
        </button>
        <template v-else>{{ video.title }}</template>
      </h1>
      <div v-if="reviewProgress && !published" class="readiness" :class="{ ready: reviewProgress.readyToPublish }"
        :title="book ? `字幕已确认 ${book.subtitles.length - book.unconfirmed.subtitle_segment}/${book.subtitles.length} · 章节已确认 ${book.chapters.length - book.unconfirmed.chapter}/${book.chapters.length}` : undefined"
        role="status">
        <div class="readiness-meta tabular">
          <span>{{ reviewProgress.readyToPublish ? '全部已确认' : `总进度 ${reviewProgress.confirmedItems}/${reviewProgress.totalItems}` }}</span>
          <strong>{{ reviewProgress.percent }}%</strong>
        </div>
        <div class="readiness-track" aria-hidden="true">
          <div class="readiness-fill" :style="{ width: `${reviewProgress.percent}%` }"></div>
        </div>
      </div>
      <span v-if="book" class="badge" :data-status="book.video.video_status">{{ published ? '已发布' : '待审核' }}</span>
      <button class="secondary" type="button" :disabled="busy" @click="refresh">
        {{ loading ? '正在读取…' : '刷新审核稿' }}
      </button>
      <template v-if="book && !published">
        <button
          v-if="teacher && otherTabPending"
          type="button"
          class="blocker-pill"
          @click="switchTo(otherTabPending)"
        >
          去确认{{ otherTabPending === 'chapter' ? '章节' : '字幕' }}（{{ book.unconfirmed[otherTabPending] }}）
        </button>
        <span
          v-else-if="teacher && publishBlockReason"
          id="publish-block-reason"
          class="blocker-text"
        >{{ publishBlockReason }}</span>
        <button v-if="teacher" type="button" class="primary"
          :title="publishBlockReason || '发布并开放学生访问'"
          :aria-describedby="publishBlockReason && !otherTabPending ? 'publish-block-reason' : undefined"
          :disabled="locked || !!original || !ready ||
          !!book.unconfirmed.subtitle_segment || !!book.unconfirmed.chapter" @click="publish">发布视频</button>
        <button v-else type="button" class="primary" :disabled="locked || !!original || !ready" @click="submit">提交审核</button>
      </template>
    </header>
    <p v-if="error" role="alert" class="error">{{ error }}</p>
    <p v-if="message" class="success" role="status">{{ message }}</p>
    <p v-if="!book && loading" role="status" class="state">正在读取字幕与章节…</p>
    <p v-else-if="book?.generation?.progress === 'processing'" class="state">字幕和章节正在生成。</p>
    <p v-else-if="book?.generation?.progress === 'failed'" class="error">生成失败 · {{ book.generation.failure_reason }}</p>
    <template v-else-if="book">
      <div class="stage">
        <section class="source" :class="{ composing: !!draft }" aria-label="原视频与校对">
          <div class="player-frame">
            <video ref="player" controls playsinline preload="metadata" :src="preview" :aria-label="video.title"
              @loadedmetadata="syncReviewCaptionTracks(); waitingFor && seek(waitingFor)" @timeupdate="updateTime" @seeked="updateTime"
              @seeking="updateTime" @error="failedMedia" @canplay="mediaError = ''"
              @enterpictureinpicture="syncReviewCaptionTracks"
              @leavepictureinpicture="syncReviewCaptionTracks"
              @webkitbeginfullscreen="syncReviewCaptionTracks"
              @webkitendfullscreen="syncReviewCaptionTracks">
              <track
                v-if="captionTrackUrl"
                :key="captionTrackUrl"
                kind="subtitles"
                srclang="zh"
                label="审核字幕"
                :src="captionTrackUrl"
                @load="syncReviewCaptionTracks"
              >
            </video>
            <div v-if="ccEnabled && activeCaptionText && !nativeCaptionActive" class="review-cc-overlay" aria-hidden="true">
              <span>{{ activeCaptionText }}</span>
            </div>
          </div>
          <div class="transport">
            <output>{{ timecode(time) }} <span>/ {{ timecode(book.video.duration_seconds) }}</span></output>
            <span v-if="mediaError" class="media-error" role="alert">{{ mediaError }}
              <button class="link" type="button" @click="player?.load()">重载预览</button>
            </span>
            <div v-else class="transport-right">
              <button
                v-if="book.subtitles.length"
                type="button"
                class="cc-chip"
                :class="{ active: ccEnabled }"
                :aria-pressed="ccEnabled"
                title="开启或关闭画面字幕（CC）"
                @click="toggleCc"
              >CC</button>
              <span class="hint"><kbd>空格</kbd> 播放 / 暂停</span>
            </div>
          </div>
          <form v-if="original && draft" ref="editor" class="editor" tabindex="0" aria-label="校对编辑器"
                @submit.prevent="save" @keydown="handleEditorKeydown">
            <div class="bar">
              <strong>校对{{ label }} · 第 {{ original.sequence_no }} {{ subtitle ? '句' : '章' }}</strong>
              <span v-if="dirty" class="badge" data-status="pending_review">未保存</span>
              <button class="link audition-btn" type="button" @click="auditionClip">
                <svg width="12" height="12" viewBox="0 0 12 12" fill="currentColor" aria-hidden="true"><path d="M2 1v10l9-5z" /></svg>
                {{ auditionEnd !== null ? '试听中…' : '单句试听' }}
              </button>
              <button class="link" type="button" @click="seek(entryId(original))">重听原声</button>
              <button class="secondary" type="button" :disabled="busy" @click="canLeave() && (stopAudition(), clearEditor())">取消</button>
              <button v-if="!published" type="button" class="secondary" :disabled="locked || !pending" @click="saveAndNext">
                保存并下一条
              </button>
              <button type="submit" class="primary" :disabled="locked || !pending">{{ saving ? '保存中…' : '保存修改' }}</button>
            </div>
            <div v-if="current && original.version !== current.version" class="compare">
              <p>最新第 {{ current.version }} 版 · {{ timecode(current.start_seconds) }} – {{ timecode(current.end_seconds) }}</p>
              <p>{{ 'text' in current ? current.text : current.title + ' · ' + current.summary }}</p>
              <button class="link" type="button" @click="startLatest">按最新版本重新编辑</button>
            </div>
            <fieldset :disabled="busy">
              <label v-if="!subtitle" class="field title">章节标题<input v-model="draft.title"></label>
              <label class="field body">{{ subtitle ? '字幕文本' : '章节摘要' }}
                <textarea v-if="subtitle" v-model="draft.text" rows="2" />
                <textarea v-else v-model="draft.summary" rows="3" />
              </label>
              <div class="field time-field">
                <div class="time-head">
                  <label for="review-start-sec">开始（秒）</label>
                  <span class="time-preview tabular">{{ draftStartPreview }}</span>
                </div>
                <div class="time-controls">
                  <button type="button" class="nudge-btn" title="减 0.5 秒" @click="nudgeTime('start', -0.5)">-0.5</button>
                  <input id="review-start-sec" v-model="draft.start" inputmode="decimal" class="tabular">
                  <button type="button" class="nudge-btn" title="加 0.5 秒" @click="nudgeTime('start', 0.5)">+0.5</button>
                  <button type="button" class="capture-btn" title="填入当前播放时间" @click="captureTime('start')">取当前</button>
                </div>
              </div>
              <div class="field time-field">
                <div class="time-head">
                  <label for="review-end-sec">结束（秒）</label>
                  <span class="time-preview tabular">{{ draftEndPreview }}</span>
                </div>
                <div class="time-controls">
                  <button type="button" class="nudge-btn" title="减 0.5 秒" @click="nudgeTime('end', -0.5)">-0.5</button>
                  <input id="review-end-sec" v-model="draft.end" inputmode="decimal" class="tabular">
                  <button type="button" class="nudge-btn" title="加 0.5 秒" @click="nudgeTime('end', 0.5)">+0.5</button>
                  <button type="button" class="capture-btn" title="填入当前播放时间" @click="captureTime('end')">取当前</button>
                </div>
              </div>
            </fieldset>
            <p v-if="invalid" class="media-error" role="alert">{{ invalid }}</p>
            <p v-else-if="published" class="hint" :class="{ 'ta-warn': !teacher }">
              {{ teacher ? '修改将暂停学生访问，重新确认并发布后恢复。' : '注意：修改将暂停学生访问，助教无发布权限，保存后请通知教师重新发布。' }}
            </p>
            <p v-else class="hint shortcut-hint"><kbd>Ctrl+Enter</kbd> 保存 · <kbd>Esc</kbd> 取消编辑</p>
          </form>
          <div v-else class="summary">
            <strong>待确认</strong>
            <span>字幕 {{ book.unconfirmed.subtitle_segment }} 句</span>
            <span>章节 {{ book.unconfirmed.chapter }} 个</span>
            <span class="hint">内容版本 {{ book.video.content_version }}</span>
          </div>
        </section>
        <aside aria-label="审核内容">
          <div class="tabs">
            <button type="button" :aria-pressed="subtitle" @click="switchTo('subtitle_segment')">字幕校对</button>
            <button type="button" :aria-pressed="!subtitle" @click="switchTo('chapter')">章节摘要</button>
          </div>
          <ReviewTimeline ref="timelineRef" v-model="selected" :rows="rows" :kind="kind" :time="time"
            :editing="original && entryId(original)" :locked="locked" :published="published"
            @seek="seek(entryId($event))" @edit="openEditor" />
          <div v-if="!published" class="confirm">
            <span v-if="original" class="hint confirm-editing-hint">编辑中，保存或取消后可批量确认</span>
            <button v-else class="secondary" type="button" :disabled="locked || !selected.length"
              @click="confirmItems(false)">确认所选（{{ selected.length }}）</button>
            <button class="link" type="button" :disabled="locked || !!original || !book.unconfirmed[kind]"
              @click="confirmItems(true)">确认全部{{ label }}</button>
          </div>
        </aside>
      </div>
      <details class="history">
        <summary>审核记录 · {{ book.revisions.length }} 条<span v-if="historyStale">记录待刷新</span>
          <span v-if="book.last_submission">上次提交 {{ date.format(new Date(book.last_submission.submitted_at)) }}</span>
        </summary>
        <p v-if="!book.revisions.length" class="hint">暂无修订记录。</p>
        <p v-for="log in book.revisions" :key="log.revision_id">
          {{ date.format(new Date(log.operated_at)) }} · {{ log.operator }} · {{ actions[log.action] }}
          {{ log.target_type === 'subtitle_segment' ? '字幕' : log.target_type === 'chapter' ? '章节' : '视频' }}
        </p>
      </details>
    </template>
  </section>
</template>

<style scoped>
.review { --control-height: 36px; display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--s4); min-width: 0; }
.titlebar, .bar, .transport, .summary, .confirm, .tabs {
  display: flex; align-items: center; gap: var(--s3); flex-wrap: wrap;
}
.review.feedback { --notice: 58px; }
.review > .error { margin: 0; }
h1 { flex: 1; min-width: 0; font-size: var(--text-xl); outline: none; overflow-wrap: anywhere; }
.title-toggle { display: flex; align-items: center; gap: var(--s2); min-width: 0; max-width: 100%; text-align: left; }
.title-toggle .link { flex: none; }
.title-toggle[aria-expanded=false] span:first-child { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.title-toggle[aria-expanded=true] span:first-child { min-width: 0; overflow-wrap: anywhere; }
.stage { display: grid; grid-template-columns: minmax(0, 1.6fr) minmax(400px, 1fr); gap: var(--s5); }
.readiness {
  display: grid;
  gap: 4px;
  min-width: 148px;
  cursor: help;
}
.readiness-meta {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 0.72rem;
  color: var(--muted);
}
.readiness-meta strong { color: var(--accent); font-family: var(--mono); }
.readiness.ready .readiness-meta strong,
.readiness.ready .readiness-meta span { color: var(--success); font-weight: 600; }
.readiness-track {
  height: 5px;
  border-radius: var(--pill);
  background: var(--surface-hover);
  overflow: hidden;
}
.readiness-fill {
  height: 100%;
  border-radius: inherit;
  background: var(--accent);
  transition: width 260ms var(--ease-out), background-color 200ms var(--ease-out);
}
.readiness.ready .readiness-fill { background: var(--success); }
.blocker-pill, .blocker-text {
  font-size: var(--text-xs);
  white-space: nowrap;
}
.blocker-pill {
  padding: 5px 10px;
  border-radius: var(--pill);
  background: var(--amber-soft);
  color: var(--warning);
  font-weight: 600;
}
.blocker-pill:hover { opacity: .88; }
.blocker-text { color: var(--warning); }
.ta-warn { color: var(--warning); font-weight: 500; }
.shortcut-hint kbd {
  background: var(--surface);
  color: var(--muted);
  border-color: var(--rule-strong);
  font-size: 0.68rem;
}
.confirm-editing-hint { font-size: var(--text-xs); }
.source, aside {
  min-width: 0; height: clamp(410px, calc(100svh - 204px - var(--notice, 0px)), 850px); display: grid;
  background: var(--paper); border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card); overflow: hidden;
}
.source { grid-template-rows: minmax(0, 1fr) auto auto; }
.composing { grid-template-rows: minmax(145px, 1fr) auto minmax(0, auto); }
.player-frame {
  position: relative;
  min-height: 0;
  width: 100%;
  height: 100%;
  background: var(--stage-bg);
  overflow: hidden;
}
video { display: block; width: 100%; height: 100%; min-height: 0; background: var(--stage-bg); }
.review-cc-overlay {
  position: absolute;
  bottom: 50px;
  left: 50%;
  transform: translateX(-50%);
  max-width: min(88%, 680px);
  z-index: 4;
  pointer-events: none;
  text-align: center;
}
.review-cc-overlay span {
  display: inline-block;
  padding: 4px 12px;
  border-radius: 6px;
  background: rgba(11, 15, 25, 0.8);
  color: #f9fafb;
  font-size: clamp(0.84rem, 1.25vw, 0.98rem);
  line-height: 1.45;
  white-space: pre-line;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.45);
}
.composing .review-cc-overlay { bottom: 42px; }
.composing .review-cc-overlay span { font-size: 0.82rem; padding: 3px 10px; }
.transport-right {
  display: inline-flex;
  align-items: center;
  gap: 10px;
}
.cc-chip {
  padding: 2px 7px;
  border-radius: 5px;
  background: rgba(255, 255, 255, 0.1);
  border: 1px solid rgba(255, 255, 255, 0.16);
  color: rgba(255, 255, 255, 0.78);
  font: 600 0.7rem/1.3 var(--mono);
  transition: background-color var(--dur-fast) var(--ease-out), color var(--dur-fast) var(--ease-out), border-color var(--dur-fast) var(--ease-out);
}
.cc-chip:hover {
  background: rgba(255, 255, 255, 0.18);
  color: #fff;
}
.cc-chip.active {
  background: rgba(59, 130, 246, 0.34);
  border-color: #60a5fa;
  color: #fff;
}
.transport, .summary, .confirm { padding: var(--s3) var(--s4); justify-content: space-between; }
.transport { background: var(--stage-bg); color: rgba(255, 255, 255, 0.85); border-top: 1px solid rgba(255, 255, 255, 0.08); }
output, kbd { font: 600 var(--text-sm) var(--mono); }
output span { color: rgba(255, 255, 255, 0.55); font-weight: 400; }
.transport .hint { color: rgba(255, 255, 255, 0.58); font-size: var(--text-xs); }
kbd { background: rgba(255, 255, 255, 0.12); color: #fff; padding: 1px 6px; border: 1px solid rgba(255, 255, 255, 0.16); border-radius: 5px; font-size: 0.72rem; }
.media-error { color: var(--error); font-size: var(--text-sm); }
.summary, .editor, .confirm { border-top: 1px solid var(--rule); font-size: var(--text-sm); }
.summary { justify-content: flex-start; padding-block: var(--s3); background: var(--canvas); }
.summary .hint, .audition-btn { margin-left: auto; }
.audition-btn { display: inline-flex; align-items: center; gap: 4px; color: var(--warning); }
.audition-btn:hover { color: var(--ink); }
aside { grid-template-rows: auto minmax(0, 1fr) auto; }
.tabs { border-bottom: 1px solid var(--rule); padding: 6px 8px; gap: 4px; background: var(--canvas); }
.tabs button {
  flex: 1 1 0;
  padding: 7px var(--s2);
  border-radius: var(--radius-sm);
  color: var(--muted);
  font-weight: 600;
  font-size: var(--text-sm);
  transition: background-color var(--dur-fast) var(--ease-out), color var(--dur-fast) var(--ease-out), box-shadow var(--dur-fast) var(--ease-out);
}
.tabs [aria-pressed=true] {
  background: var(--paper);
  color: var(--accent);
  box-shadow: 0 1px 2px rgba(17, 24, 39, 0.08), 0 0 0 1px rgba(17, 24, 39, 0.05);
}
.editor { min-height: 0; display: grid; align-content: start; overflow-y: auto; gap: var(--s2); padding: var(--s3) var(--s4); background: var(--paper); }
fieldset { margin: 0; padding: 0; min-width: 0; border: none; display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: var(--s2) var(--s3); }
.title, .body { grid-column: 1 / -1; }
.time-head { display: flex; justify-content: space-between; align-items: baseline; gap: 6px; }
.time-head label { font-size: var(--text-xs); }
.time-preview { font: 600 0.72rem/1 var(--mono); color: var(--subtle); }
.time-controls { display: flex; align-items: center; gap: 4px; }
.time-controls input { flex: 1 1 0; min-width: 56px; padding-inline: 8px; font-family: var(--mono); font-size: var(--text-xs); }
.nudge-btn, .capture-btn {
  flex: none;
  min-height: var(--control-height);
  padding: 0 7px;
  border-radius: var(--radius-sm);
  background: var(--canvas);
  box-shadow: inset 0 0 0 1px var(--rule-strong);
  color: var(--muted);
  font-size: 0.72rem;
  font-weight: 600;
  font-family: var(--mono);
  white-space: nowrap;
  transition: background-color var(--dur-fast) var(--ease-out), color var(--dur-fast) var(--ease-out);
}
.nudge-btn:hover, .capture-btn:hover { background: var(--accent-soft); color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent-border); }
.capture-btn { font-family: inherit; color: var(--accent); }
.field { align-content: start; gap: var(--s1); }
textarea { font: inherit; color: inherit; border: 1px solid var(--control-line); border-radius: var(--radius); padding: var(--s2); resize: vertical; min-width: 0; }
.compare, .success { padding: var(--s2) var(--s3); border-radius: var(--radius); overflow-wrap: anywhere; }
.compare { background: var(--warning-soft); }
.success { background: var(--success-soft); color: var(--success); }
.history { color: var(--muted); font-size: var(--text-sm); overflow-wrap: anywhere; }
.history span { margin-left: var(--s3); }
@media (max-width: 960px) {
  .stage { grid-template-columns: minmax(0, 1fr); gap: var(--s3); }
  .source, .composing { height: auto; min-height: 0; grid-template-rows: auto auto auto; }
  video { aspect-ratio: 16 / 9; height: auto; max-height: 45svh; }
  aside { height: 560px; }
  .editor { overflow-y: visible; }
  h1 { font-size: var(--text-lg); min-width: 50%; }
  .titlebar, .summary, .bar { gap: var(--s2); }
  fieldset { grid-template-columns: 1fr 1fr; }
  .body { grid-column: 1 / -1; }
  .summary .hint { margin-left: 0; }
  .transport .hint { display: none; }
}
@media (min-width: 961px) and (max-height: 650px) {
  .review { gap: var(--s2); --control-height: 32px; }
  .transport, .summary, .editor { padding-block: var(--s2); }
  .title { grid-template-columns: auto minmax(0, 1fr); align-items: center; gap: var(--s3); }
  .editor input, .editor textarea, .bar button { padding-block: var(--s1); }
  .source, aside { height: max(365px, calc(100svh - 170px - var(--notice, 0px))); }
}
@media (max-width: 700px) {
  .review { gap: var(--s2); --control-height: 32px; }
  .stage { display: contents; }
  .source { order: -1; border-radius: 0; border-inline: 0; }
  .titlebar, .history { padding-inline: var(--s3); }
  .titlebar { gap: var(--s1) var(--s2); }
  .titlebar button { padding-block: var(--s1); }
  .titlebar h1 { min-width: 42%; }
  .titlebar .secondary, .titlebar .primary { padding-inline: var(--s2); }
  .transport, .summary { padding: var(--s2) var(--s3); }
  .summary { gap: var(--s1) var(--s2); font-size: var(--text-xs); }
  .summary .hint { margin-left: auto; font-size: inherit; }
  .editor { padding: var(--s2) var(--s3); }
  fieldset { grid-template-columns: minmax(0, 1fr); }
  .confirm { padding-inline: var(--s2); }
  aside { height: 490px; border-radius: var(--radius); margin-inline: var(--s2); }
  .success, .review > .error { margin-inline: var(--s2); }
}
</style>
