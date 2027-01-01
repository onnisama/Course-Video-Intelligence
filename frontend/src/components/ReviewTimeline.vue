<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { entryId, type Entry, type Kind } from '../reviewApi'
import { indexTimeline, reviewBadges, timecode } from '../review'
import { filterReviewRows } from '../learningHelpers'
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
const filterMode = ref<'all' | 'pending'>('all')
const searchQuery = ref('')
const highlightId = ref('')
let highlightTimer: ReturnType<typeof setTimeout> | undefined
const rowHeight = 124
const subtitle = computed(() => props.kind === 'subtitle_segment')
const pendingCount = computed(() => props.rows.filter(row => row.confirmation === 'pending').length)
const displayRows = computed(() => filterReviewRows(props.rows, {
  onlyPending: !props.published && filterMode.value === 'pending',
  query: searchQuery.value,
}))
const hasFilter = computed(() => (!props.published && filterMode.value === 'pending') || Boolean(searchQuery.value.trim()))
const pendingDisplayIds = computed(() => displayRows.value
  .filter(row => row.confirmation === 'pending')
  .slice(0, 200)
  .map(row => entryId(row)))
const allVisibleSelected = computed(() => (
  pendingDisplayIds.value.length > 0 &&
  pendingDisplayIds.value.every(id => selected.value.includes(id))
))
const first = computed(() => Math.max(0, Math.floor(offset.value / rowHeight) - 4))
const visible = computed(() => displayRows.value.slice(first.value, first.value + Math.ceil(height.value / rowHeight) + 9))
const index = computed(() => indexTimeline(displayRows.value))
const active = computed(() => index.value(props.time))
const primary = computed(() => active.value.find(i => entryId(displayRows.value[i]) === preferred.value) ?? active.value[0])
const following = computed(() => !manual.value && !props.editing)
let observer: ResizeObserver | undefined

function toggleSelectAllVisible() {
  if (props.locked || props.editing || props.published) return
  if (allVisibleSelected.value) {
    const removeSet = new Set(pendingDisplayIds.value)
    selected.value = selected.value.filter(id => !removeSet.has(id))
  } else {
    const next = new Set(selected.value)
    for (const id of pendingDisplayIds.value) {
      if (next.size >= 200) break
      next.add(id)
    }
    selected.value = [...next]
  }
}

function resetFilters() {
  filterMode.value = 'all'
  searchQuery.value = ''
  offset.value = 0
  if (viewport.value) viewport.value.scrollTop = 0
}

async function scrollToEntry(id: string) {
  let targetIndex = displayRows.value.findIndex(row => entryId(row) === id)
  if (targetIndex === -1 && props.rows.some(row => entryId(row) === id)) {
    resetFilters()
    await nextTick()
    targetIndex = displayRows.value.findIndex(row => entryId(row) === id)
  }
  if (targetIndex === -1) return
  preferred.value = id
  manual.value = true
  await nextTick()
  const el = viewport.value
  if (el) {
    const top = Math.max(0, (targetIndex + 0.5) * rowHeight - el.clientHeight / 2)
    el.scrollTo({
      top,
      behavior: !matchMedia('(prefers-reduced-motion: reduce)').matches ? 'smooth' : 'instant',
    })
    offset.value = top
  }
  highlightId.value = id
  if (highlightTimer) clearTimeout(highlightTimer)
  highlightTimer = setTimeout(() => {
    highlightId.value = ''
    highlightTimer = undefined
  }, 2400)
}

defineExpose({ scrollToEntry, resetFilters })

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
  if (!displayRows.value.length || !viewport.value) return
  event.preventDefault()
  const page = Math.max(1, Math.floor(height.value / rowHeight))
  const steps: Record<string, number> = { ArrowUp: -1, ArrowDown: 1, PageUp: -page, PageDown: page }
  const last = displayRows.value.length - 1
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

watch([filterMode, searchQuery], () => {
  offset.value = 0
  if (viewport.value) viewport.value.scrollTop = 0
})
watch(primary, () => center(), { flush: 'post' })
watch(() => props.kind, async () => {
  preferred.value = ''
  manual.value = false
  filterMode.value = 'all'
  searchQuery.value = ''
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
onBeforeUnmount(() => {
  if (highlightTimer) clearTimeout(highlightTimer)
  observer?.disconnect()
})
</script>

<template>
  <div class="timeline">
    <div class="toolbar">
      <span class="tabular">{{ displayRows.length }}<template v-if="hasFilter"> / {{ rows.length }}</template> {{ subtitle ? '句字幕' : '个章节' }}</span>
      <div class="toolbar-actions">
        <button
          v-if="!published && pendingDisplayIds.length"
          type="button"
          class="link"
          :disabled="locked || !!editing"
          @click="toggleSelectAllVisible"
        >{{ allVisibleSelected ? '取消全选' : `全选未确认(${pendingDisplayIds.length})` }}</button>
        <button type="button" class="link" :disabled="!!editing || !active.length" @click="follow">
          {{ following ? '正在跟随' : editing ? '编辑中 · 暂停跟随' : subtitle ? '回到当前句' : '回到当前章' }}
        </button>
      </div>
    </div>
    <div class="filter-bar">
      <div v-if="!published" class="filter-chips" role="group" aria-label="筛选确认状态">
        <button type="button" :aria-pressed="filterMode === 'all'" @click="filterMode = 'all'">全部</button>
        <button type="button" class="tabular" :aria-pressed="filterMode === 'pending'" @click="filterMode = 'pending'">
          未确认 {{ pendingCount }}
        </button>
      </div>
      <div class="search-box">
        <input
          v-model="searchQuery"
          type="search"
          :aria-label="subtitle ? '搜索字幕内容' : '搜索章节标题或摘要'"
          :placeholder="subtitle ? '过滤字幕关键词…' : '过滤章节关键词…'"
        >
        <button v-if="searchQuery" type="button" class="clear-search" aria-label="清除关键词" @click="searchQuery = ''">×</button>
      </div>
    </div>
    <div ref="viewport" class="viewport" tabindex="0" role="region" :aria-label="subtitle ? '字幕时间轴' : '章节时间轴'"
         @scroll="offset = viewport?.scrollTop ?? 0" @wheel.passive="browse" @touchmove.passive="browse"
         @pointerdown.self="browse" @keydown="navigate" @focusin="focusRow">
      <div v-if="!displayRows.length" class="empty">
        <p>{{ hasFilter ? '当前筛选条件下没有匹配条目。' : `暂无${subtitle ? '字幕' : '章节摘要'}。` }}</p>
        <button v-if="hasFilter" type="button" class="link" @click="resetFilters">清除筛选</button>
      </div>
      <div v-else role="list" :style="{ height: displayRows.length * rowHeight + 'px' }">
        <article v-for="(item, i) in visible" :key="entryId(item)" role="listitem" :data-index="first + i"
          :aria-posinset="first + i + 1" :aria-setsize="displayRows.length"
          :style="{ top: (first + i) * rowHeight + 'px', height: rowHeight + 'px' }"
          :class="{
            active: active.includes(first + i),
            editing: editing === entryId(item),
            highlighted: highlightId === entryId(item),
            confirmed: item.confirmation === 'confirmed',
            pending: item.confirmation === 'pending',
            revised: item.version > 1,
          }">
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
.timeline { min-height: 0; display: grid; grid-template-rows: auto auto minmax(0, 1fr); }
.toolbar, .row-head, .row-foot { display: flex; gap: var(--s2); align-items: center; justify-content: space-between; }
.toolbar-actions { display: inline-flex; align-items: center; gap: var(--s3); flex-wrap: wrap; }
.toolbar, .row-foot { color: var(--muted); font-size: var(--text-xs); }
.toolbar { padding: var(--s2) var(--s4); border-bottom: 1px solid var(--rule); background: var(--paper); }
.filter-bar {
  display: flex;
  align-items: center;
  gap: var(--s2);
  padding: 6px var(--s3);
  border-bottom: 1px solid var(--rule);
  background: var(--canvas);
}
.filter-chips {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border-radius: var(--radius-sm);
  background: var(--surface);
}
.filter-chips button {
  padding: 3px 8px;
  border-radius: 5px;
  font-size: 0.72rem;
  font-weight: 600;
  color: var(--muted);
  white-space: nowrap;
}
.filter-chips button[aria-pressed="true"] {
  background: var(--paper);
  color: var(--accent);
  box-shadow: 0 1px 2px rgba(17, 24, 39, 0.08);
}
.search-box {
  position: relative;
  flex: 1 1 auto;
  min-width: 0;
}
.search-box input {
  width: 100%;
  min-height: 28px;
  height: 28px;
  padding: 2px 24px 2px 8px;
  font-size: var(--text-xs);
  background: var(--paper);
}
.clear-search {
  position: absolute;
  right: 4px;
  top: 50%;
  transform: translateY(-50%);
  width: 20px;
  height: 20px;
  border-radius: 50%;
  color: var(--subtle);
  display: grid;
  place-items: center;
  font-size: 0.9rem;
  line-height: 1;
}
.clear-search:hover { background: var(--surface); color: var(--ink); }
.empty { padding: var(--s6); display: grid; justify-items: center; gap: var(--s2); text-align: center; color: var(--muted); font-size: var(--text-sm); }
article {
  position: absolute; inset-inline: 0; padding: var(--s3) var(--s4);
  border-bottom: 1px solid var(--rule); border-left: 3px solid transparent;
  display: grid; align-content: space-between; gap: var(--s1);
  transition: background-color var(--dur-fast) var(--ease-out);
}
article.pending { border-left-color: rgba(217, 119, 6, 0.5); }
article.revised { border-left-color: var(--accent-border); }
article.confirmed { border-left-color: rgba(15, 107, 75, 0.55); }
article:hover { background: var(--canvas); }
article.active { background: var(--accent-soft); border-left-color: var(--accent); }
article.editing { box-shadow: inset 0 0 0 2px var(--accent); }
article.highlighted {
  background: var(--amber-soft);
  box-shadow: inset 0 0 0 2px var(--amber);
}
.row-head { justify-content: flex-start; color: var(--accent-hover); font-size: var(--text-xs); }
.viewport { overflow-y: auto; overscroll-behavior: contain; position: relative; overflow-anchor: none; }
.viewport:focus-visible { box-shadow: inset 0 0 0 2px var(--accent); }
.viewport > div { position: relative; }
.stamp {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 7px;
  border-radius: var(--radius-sm);
  background: var(--canvas);
  color: var(--accent);
  font: 600 var(--text-xs) var(--mono);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.active .stamp { background: var(--accent); color: #fff; }
.stamp:hover { opacity: .88; }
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
