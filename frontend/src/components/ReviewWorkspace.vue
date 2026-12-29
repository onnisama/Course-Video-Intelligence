<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import type { CourseVideo } from '../api'
import { canSeek, shortcutAllowed, timecode } from '../review'
import { entryId, type Entry } from '../reviewApi'
import { useReview } from '../useReview'
import ReviewTimeline from './ReviewTimeline.vue'

const props = defineProps<{ video: CourseVideo; teacher: boolean }>()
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
const time = ref(0)
const waitingFor = ref<string>()
const mediaError = ref('')
const subtitle = computed(() => kind.value === 'subtitle_segment')
const label = computed(() => subtitle.value ? '字幕' : '章节')
const ready = computed(() => book.value && book.value.subtitles.length && book.value.chapters.length)
const actions = { edit: '修订', confirm: '确认', publish: '发布' }
const date = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' })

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
  time.value = player.value?.currentTime ?? 0
}

async function openEditor(item: Entry) {
  edit(item)
  if (!original.value || entryId(original.value) !== entryId(item)) return
  await nextTick()
  editor.value?.querySelector<HTMLElement>('textarea,input')?.focus()
}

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

onMounted(() => {
  heading.value?.focus({ preventScroll: true })
  window.scrollTo(0, 0)
  window.addEventListener('keydown', keydown)
  window.addEventListener('beforeunload', beforeUnload)
  void refresh()
})
onBeforeUnmount(() => {
  dispose()
  window.removeEventListener('beforeunload', beforeUnload)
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
      <span v-if="book" class="badge" :data-status="book.video.video_status">{{ published ? '已发布' : '待审核' }}</span>
      <button class="secondary" type="button" :disabled="busy" @click="refresh">
        {{ loading ? '正在读取…' : '刷新审核稿' }}
      </button>
      <template v-if="book && !published">
        <button v-if="teacher" type="button" class="primary" :disabled="locked || !!original || !ready ||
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
          <video ref="player" controls playsinline preload="metadata" :src="preview" :aria-label="video.title"
            @loadedmetadata="waitingFor && seek(waitingFor)" @timeupdate="updateTime" @seeked="updateTime"
            @seeking="updateTime" @error="failedMedia" @canplay="mediaError = ''" />
          <div class="transport">
            <output>{{ timecode(time) }} <span>/ {{ timecode(book.video.duration_seconds) }}</span></output>
            <span v-if="mediaError" class="media-error" role="alert">{{ mediaError }}
              <button class="link" type="button" @click="player?.load()">重载预览</button>
            </span>
            <span v-else class="hint"><kbd>空格</kbd> 播放 / 暂停</span>
          </div>
          <form v-if="original && draft" ref="editor" class="editor" tabindex="0" aria-label="校对编辑器" @submit.prevent="save">
            <div class="bar">
              <strong>校对{{ label }} · 第 {{ original.sequence_no }} {{ subtitle ? '句' : '章' }}</strong>
              <span v-if="dirty" class="badge" data-status="pending_review">未保存</span>
              <button class="link" type="button" @click="seek(entryId(original))">重听原声</button>
              <button class="secondary" type="button" :disabled="busy" @click="canLeave() && clearEditor()">取消</button>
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
              <label class="field">开始（秒）<input v-model="draft.start" inputmode="decimal"></label>
              <label class="field">结束（秒）<input v-model="draft.end" inputmode="decimal"></label>
            </fieldset>
            <p v-if="invalid" class="media-error" role="alert">{{ invalid }}</p>
            <p v-else-if="published" class="hint">修改将暂停学生访问，重新发布后恢复。</p>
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
          <ReviewTimeline v-model="selected" :rows="rows" :kind="kind" :time="time"
            :editing="original && entryId(original)" :locked="locked" :published="published"
            @seek="seek(entryId($event))" @edit="openEditor" />
          <div v-if="!published" class="confirm">
            <button class="secondary" type="button" :disabled="locked || !!original || !selected.length"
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
.stage { display: grid; grid-template-columns: minmax(0, 1.65fr) minmax(390px, 1fr); gap: var(--s5); }
.source, aside {
  min-width: 0; height: clamp(390px, calc(100svh - 204px - var(--notice, 0px)), 850px); display: grid;
  background: var(--paper); border: var(--border); border-radius: var(--radius-lg);
  box-shadow: var(--shadow); overflow: hidden;
}
.source { grid-template-rows: minmax(0, 1fr) auto auto; }
.composing { grid-template-rows: minmax(145px, 1fr) auto minmax(0, auto); }
video { display: block; width: 100%; height: 100%; min-height: 0; background: var(--ink); }
.transport, .summary, .confirm { padding: var(--s3) var(--s4); justify-content: space-between; }
.transport { background: var(--canvas); }
output, kbd { font: 600 var(--text-sm) var(--mono); }
output span { color: var(--muted); font-weight: 400; }
kbd { background: var(--paper); padding: 2px var(--s2); border: var(--border); border-radius: var(--radius-sm); }
.media-error { color: var(--error); font-size: var(--text-sm); }
.summary, .editor, .confirm { border-top: var(--border); font-size: var(--text-sm); }
.summary { justify-content: flex-start; padding-block: var(--s4); }
.summary .hint, .bar .link { margin-left: auto; }
aside { grid-template-rows: auto minmax(0, 1fr) auto; }
.tabs { border-bottom: var(--border); padding-inline: var(--s4); gap: var(--s6); }
.tabs button { padding: var(--s3) var(--s1); border-bottom: 3px solid transparent; color: var(--muted); font-weight: 600; }
.tabs [aria-pressed=true] { color: var(--accent-hover); border-color: var(--accent); }
.editor { min-height: 0; display: grid; align-content: start; overflow-y: auto; gap: var(--s2); padding: var(--s3) var(--s4); }
fieldset { margin: 0; padding: 0; min-width: 0; border: none; display: grid; grid-template-columns: minmax(0, 1fr) 105px 105px; gap: var(--s2); }
.title { grid-column: 1 / -1; }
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
  .confirm { padding-inline: var(--s2); }
  aside { height: 490px; border-radius: var(--radius); margin-inline: var(--s2); }
  .success, .review > .error { margin-inline: var(--s2); }
}
</style>
