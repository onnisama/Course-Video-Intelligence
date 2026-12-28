<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { entryId, type Entry, type Kind } from '../reviewApi'
import { indexTimeline, reviewBadges, timecode } from '../review'
import { computeScrollAdjustment } from '../studentPlayer'

const props = defineProps<{
  rows: Entry[]; kind: Kind; time: number; editing?: string; locked: boolean; published: boolean
}>()
const selected = defineModel<string[]>({ required: true })
const emit = defineEmits<{ seek: [item: Entry]; edit: [item: Entry] }>()
const viewport = ref<HTMLElement>()
const offset = ref(0)
const height = ref(0)
const manual = ref(false)
const preferred = ref('')
const rowHeight = 124
const first = computed(() => Math.max(0, Math.floor(offset.value / rowHeight) - 4))
const visible = computed(() => props.rows.slice(first.value, first.value + Math.ceil(height.value / rowHeight) + 9))
const index = computed(() => indexTimeline(props.rows))
const active = computed(() => index.value(props.time))
const primary = computed(() => active.value.find(i => entryId(props.rows[i]) === preferred.value) ?? active.value[0])
const subtitle = computed(() => props.kind === 'subtitle_segment')
const following = computed(() => !manual.value && !props.editing)
let observer: ResizeObserver | undefined

function center(smooth = true) {
  const el = viewport.value
  if (!el || primary.value === undefined || !following.value) return
  el.scrollTo({
    top: Math.max(0, (primary.value + 0.5) * rowHeight - el.clientHeight / 2),
    behavior: smooth && !matchMedia('(prefers-reduced-motion: reduce)').matches ? 'smooth' : 'instant',
  })
}

function follow() {
  manual.value = false
  viewport.value?.focus({ preventScroll: true })
  center()
}

function seek(item: Entry) {
  preferred.value = entryId(item)
  // 定位完成后把空格交回播放器，焦点不留在会重复触发 seek 的按钮上。
  manual.value = false
  viewport.value?.focus({ preventScroll: true })
  emit('seek', item)
  void nextTick(() => center())
}

// 仅用户的滚动、键盘导航和编辑暂停跟随。程序滚动产生的 scroll 只更新可视窗口。
function browse() {
  const el = viewport.value
  // 接手时中止未结束的平滑跟随，避免滚动动画继续把键盘焦点移出可视区。
  if (following.value && el) el.scrollTo({ top: el.scrollTop, behavior: 'instant' })
  manual.value = true
}

function focusRow(event: FocusEvent) {
  const target = event.target
  if (!(target instanceof HTMLElement) || target === viewport.value) return
  if (!target.matches('.stamp') || target.matches(':focus-visible')) browse()
}

function reveal(button: HTMLButtonElement) {
  button.focus({ preventScroll: true })
  const bounds = button.getBoundingClientRect()
  const delta = computeScrollAdjustment(bounds.top, bounds.bottom, window.innerHeight)
  if (delta) window.scrollBy({ top: delta, behavior: 'instant' })
}

async function navigate(event: KeyboardEvent) {
  if (!['ArrowUp', 'ArrowDown', 'Home', 'End', 'PageUp', 'PageDown'].includes(event.key)) return
  browse()
  const row = (event.target as HTMLElement).closest<HTMLElement>('[data-index]')
  if (!props.rows.length || !viewport.value) return
  event.preventDefault()
  const page = Math.max(1, Math.floor(height.value / rowHeight))
  const steps: Record<string, number> = { ArrowUp: -1, ArrowDown: 1, PageUp: -page, PageDown: page }
  const last = props.rows.length - 1
  const from = row ? Number(row.dataset.index) : primary.value ?? Math.floor(offset.value / rowHeight)
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? last
    : Math.max(0, Math.min(last, from + steps[event.key]))
  const el = viewport.value
  const top = next * rowHeight - el.scrollTop
  const delta = computeScrollAdjustment(top, top + rowHeight, el.clientHeight, 0)
  if (delta) el.scrollBy({ top: delta, behavior: 'instant' })
  offset.value = el.scrollTop
  await nextTick()
  const button = el.querySelector<HTMLButtonElement>(`[data-index="${next}"] .stamp`)
  if (button) reveal(button)
}

watch(primary, () => center(), { flush: 'post' })
watch(() => props.kind, async () => {
  preferred.value = ''
  manual.value = false
  offset.value = 0
  await nextTick()
  if (viewport.value) viewport.value.scrollTop = 0
  center(false)
})
onMounted(() => {
  observer = new ResizeObserver(() => {
    height.value = viewport.value?.clientHeight ?? 0
    center(false)
  })
  observer.observe(viewport.value!)
})
onBeforeUnmount(() => observer?.disconnect())
</script>

<template>
  <div class="timeline">
    <div class="toolbar">
      <span>{{ rows.length }} {{ subtitle ? '句字幕' : '个章节' }}</span>
      <button type="button" class="link" :disabled="!!editing || !active.length" @click="follow">
        {{ following ? '正在跟随' : editing ? '编辑中 · 暂停跟随' : subtitle ? '回到当前句' : '回到当前章' }}
      </button>
    </div>
    <div ref="viewport" class="viewport" tabindex="0" role="region" :aria-label="subtitle ? '字幕时间轴' : '章节时间轴'"
         @scroll="offset = viewport?.scrollTop ?? 0" @wheel.passive="browse" @touchmove.passive="browse"
         @pointerdown.self="browse" @keydown="navigate" @focusin="focusRow">
      <p v-if="!rows.length" class="empty">暂无{{ subtitle ? '字幕' : '章节摘要' }}。</p>
      <div role="list" :style="{ height: rows.length * rowHeight + 'px' }">
        <article v-for="(item, i) in visible" :key="entryId(item)" role="listitem" :data-index="first + i"
          :aria-posinset="first + i + 1" :aria-setsize="rows.length"
          :style="{ top: (first + i) * rowHeight + 'px', height: rowHeight + 'px' }"
          :class="{ active: active.includes(first + i), editing: editing === entryId(item) }">
          <div class="row-head">
            <button type="button" class="stamp" :aria-label="`定位到 ${item.start_seconds} 秒`" @click="seek(item)">
              <svg width="11" height="11" viewBox="0 0 10 10" fill="currentColor" aria-hidden="true"><path d="M1 0v10l8-5z"/></svg>
              {{ timecode(item.start_seconds) }} – {{ timecode(item.end_seconds) }}
            </button>
            <strong v-if="active.includes(first + i)">{{ subtitle ? '当前句' : '当前章' }}</strong>
            <input v-if="!published && item.confirmation === 'pending'" v-model="selected" type="checkbox"
              :aria-label="`选择第 ${item.sequence_no} 项`" :value="entryId(item)"
              :disabled="locked || !!editing || (selected.length >= 200 && !selected.includes(entryId(item)))">
          </div>
          <p v-if="'text' in item" class="copy" :title="item.text">{{ item.text }}</p>
          <p v-else class="copy" :title="item.summary"><b>{{ item.title }}</b> · {{ item.summary }}</p>
          <div class="row-foot">
            <div class="badges">
              <span v-for="badge in reviewBadges(item)" :key="badge.status" class="badge" :data-status="badge.status">
                {{ badge.label }}
              </span>
            </div>
            <button class="link" type="button" :disabled="locked" @click="emit('edit', item)">
              {{ editing === entryId(item) ? '正在编辑' : subtitle ? '校对' : '查看与编辑' }}
            </button>
          </div>
        </article>
      </div>
    </div>
  </div>
</template>

<style scoped>
.badges { display: flex; gap: var(--s1); }
.badges .badge { padding: 1px 6px; }
.row-foot button { white-space: nowrap; }
.timeline { min-height: 0; display: grid; grid-template-rows: auto minmax(0, 1fr); }
.toolbar, .row-head, .row-foot { display: flex; gap: var(--s2); align-items: center; justify-content: space-between; }
.toolbar, .row-foot { color: var(--muted); font-size: var(--text-xs); }
.toolbar { padding: var(--s2) var(--s4); border-bottom: var(--border); }
.viewport { overflow-y: auto; overscroll-behavior: contain; position: relative; overflow-anchor: none; }
.viewport:focus-visible { outline-offset: -3px; }
.viewport > div { position: relative; }
.empty { padding: var(--s6); }
article {
  position: absolute; inset-inline: 0; padding: var(--s3) var(--s4);
  border-bottom: var(--border); border-left: 4px solid transparent;
  display: grid; align-content: space-between; gap: var(--s1);
}
article.active { background: var(--accent-soft); border-left-color: var(--accent-hover); }
article.editing { box-shadow: inset 0 0 0 2px var(--accent); }
.row-head { justify-content: flex-start; color: var(--accent-hover); font-size: var(--text-xs); }
.stamp { display: flex; align-items: center; gap: var(--s1); font: 600 var(--text-xs) var(--mono); white-space: nowrap; }
.stamp:hover { text-decoration: underline; }
input[type="checkbox"] { min-height: 0; width: 16px; height: 16px; margin: 0 0 0 auto; accent-color: var(--accent); }
.copy { overflow-wrap: anywhere; line-height: 1.4; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.active .copy { color: var(--accent-hover); font-weight: 600; }
@media (max-width: 440px) {
  article { padding-inline: var(--s2); }
  .stamp { font-size: .75rem; }
  .row-head, .row-foot { gap: var(--s1); }
  .badges .badge { font-size: .75rem; padding-inline: var(--s1); }
  .row-foot button { font-size: var(--text-xs); }
}
</style>
