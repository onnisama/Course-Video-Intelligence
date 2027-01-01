<script setup lang="ts">
import { nextTick, computed, ref, watch } from 'vue'

import PlayerSidePanel from './PlayerSidePanel.vue'
import { computeScrollAdjustment } from '../studentPlayer'
import type { PublishedSubtitleSegment } from '../studentSubtitleApi'
import { formatSubtitleTime, useSubtitlePanel, type SubtitlePanelProps } from '../useSubtitlePanel'

const props = defineProps<SubtitlePanelProps>()
const emit = defineEmits<{
  denied: [status: 401 | 403]
  unavailable: [videoId: string]
  'subtitles-change': [items: PublishedSubtitleSegment[]]
}>()
const { subtitles, state, activeId, locating, notice, positionError, load, locate, cancelLocate } =
  useSubtitlePanel(props, status => emit('denied', status), id => emit('unavailable', id))

const listRef = ref<HTMLOListElement | null>(null)
const manualFollow = ref(false)
const meta = computed(() => state.value === 'ready' ? `共 ${subtitles.value.length} 条` : undefined)
const allGenerated = computed(() => subtitles.value.length > 0 && subtitles.value.every(item => item.ai_generated))
const rows = computed(() => subtitles.value.map(segment => ({
  segment,
  showSource: !allGenerated.value && segment.ai_generated,
})))

function findScrollParent(el: HTMLElement): HTMLElement | null {
  let parent = el.parentElement
  while (parent) {
    const overflowY = window.getComputedStyle(parent).overflowY
    if (overflowY === 'auto' || overflowY === 'scroll') return parent
    parent = parent.parentElement
  }
  return null
}

async function scrollActiveIntoView(smooth = true) {
  if (!activeId.value || !listRef.value) return
  await nextTick()
  const target = listRef.value.querySelector<HTMLElement>(`[data-segment-id="${activeId.value}"]`)
  if (!target) return
  const container = findScrollParent(target)
  if (!container) return
  const containerRect = container.getBoundingClientRect()
  const itemRect = target.getBoundingClientRect()
  const top = itemRect.top - containerRect.top
  const bottom = itemRect.bottom - containerRect.top
  const delta = computeScrollAdjustment(top, bottom, containerRect.height, 44)
  if (delta !== 0) {
    container.scrollBy({
      top: delta,
      behavior: smooth && !matchMedia('(prefers-reduced-motion: reduce)').matches ? 'smooth' : 'instant',
    })
  }
}

function resumeFollow() {
  manualFollow.value = false
  void scrollActiveIntoView(true)
}

function pauseFollow() {
  if (state.value === 'ready' && subtitles.value.length) {
    manualFollow.value = true
  }
}

watch(activeId, (id) => {
  if (id && !manualFollow.value) {
    void scrollActiveIntoView(true)
  }
})

watch(subtitles, items => {
  if (state.value === 'ready') emit('subtitles-change', items)
})

watch(() => props.video.id, () => {
  manualFollow.value = false
})

defineExpose({ reload: load, cancelLocate })
</script>

<template>
  <PlayerSidePanel title="视频字幕">
    <template v-if="meta" #toolbar>
      <div class="subtitle-meta">
        <span v-if="allGenerated" class="source">
          <svg aria-hidden="true" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6">
            <circle cx="8" cy="8" r="6.5" />
            <path d="m4.8 8 2.1 2.1 4.3-4.4" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          AI 生成，已人工确认
        </span>
        <span class="meta-right">
          <button
            v-if="manualFollow && activeId"
            type="button"
            class="link follow-btn"
            @click="resumeFollow"
          >回到当前句</button>
          <span class="tabular">{{ meta }}</span>
          <button
            type="button"
            class="link refresh-btn"
            :disabled="state === 'loading'"
            @click="load()"
          >刷新</button>
        </span>
      </div>
    </template>

    <div v-if="state === 'loading'" class="sk-list" role="status" aria-label="正在加载视频字幕">
      <div v-for="n in 6" :key="n" class="sk-row" aria-hidden="true">
        <div class="skeleton sk-time"></div>
        <div class="skeleton sk-text"></div>
      </div>
    </div>
    <div v-else-if="state !== 'ready'" class="message" role="alert">
      <p>{{ notice }}</p>
      <button v-if="state === 'failed'" type="button" class="secondary" @click="load()">重新加载</button>
    </div>
    <template v-else>
      <p v-if="notice" class="hint message" role="status">{{ notice }}</p>
      <p v-if="!subtitles.length" class="empty message" role="status">当前视频暂无字幕</p>
      <ol v-else ref="listRef" class="subtitles" aria-label="当前视频字幕" @wheel.passive="pauseFollow" @touchmove.passive="pauseFollow">
        <li
          v-for="{ segment, showSource } in rows"
          :key="segment.segment_id"
          :data-segment-id="segment.segment_id"
          :class="{ active: segment.segment_id === activeId }"
        >
          <button
            type="button"
            class="jump"
            :aria-current="segment.segment_id === activeId ? 'true' : undefined"
            :aria-busy="segment.segment_id === locating"
            :aria-label="`跳转到 ${formatSubtitleTime(segment.start_seconds)}，${segment.text}`"
            @click="locate(segment.segment_id)"
          >
            <span class="timestamp tabular">{{ segment.segment_id === locating ? '定位中…' : formatSubtitleTime(segment.start_seconds) }}</span>
            <span class="text">{{ segment.text }}</span>
          </button>
          <div v-if="showSource || $slots.feedback" class="actions">
            <span v-if="showSource" class="source">AI 生成，已人工确认</span>
            <slot name="feedback" :segment="segment" />
          </div>
          <div v-if="positionError?.id === segment.segment_id" class="error" role="alert">
            {{ positionError.message }}
            <button v-if="positionError.retryable" type="button" class="link" @click="locate(segment.segment_id)">重试</button>
          </div>
        </li>
      </ol>
    </template>
  </PlayerSidePanel>
</template>

<style scoped>
.subtitle-meta, .source, .actions {
  display: flex;
  align-items: center;
  gap: var(--s2);
}
.subtitle-meta, .source {
  font-size: var(--text-xs);
  color: var(--muted);
}
.subtitle-meta > :last-child { margin-left: auto; }
.meta-right {
  display: inline-flex;
  align-items: center;
  gap: var(--s2);
  white-space: nowrap;
}
.refresh-btn {
  font-size: var(--text-xs);
}
.source svg { color: var(--success); flex: none; }
.sk-list {
  display: grid;
  gap: 12px;
  padding: var(--s4);
}
.sk-row {
  display: grid;
  grid-template-columns: 48px minmax(0, 1fr);
  gap: 10px;
  align-items: center;
}
.sk-time { height: 18px; }
.sk-text { height: 16px; width: 92%; }
.message {
  display: grid;
  justify-items: center;
  gap: var(--s3);
  padding: var(--s6) var(--s4);
  text-align: center;
  font-size: var(--text-sm);
}
.subtitles {
  list-style: none;
  margin: 0;
  padding: var(--s2);
  display: grid;
  gap: 2px;
}
.subtitles li {
  border-radius: var(--radius);
  border-left: 3px solid transparent;
  transition: background-color var(--dur-fast) var(--ease-out), border-color var(--dur-fast) var(--ease-out);
}
.jump {
  width: 100%;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: start;
  gap: var(--s2);
  padding: 9px 10px;
  border-radius: var(--radius);
  text-align: left;
  font-size: var(--text-sm);
}
.timestamp {
  flex: none;
  padding: 1px 6px;
  border-radius: var(--radius-sm);
  font: 600 var(--text-xs)/1.5 var(--mono);
  color: var(--accent);
  background: var(--accent-soft);
  white-space: nowrap;
}
.text {
  min-width: 0;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  line-height: 1.55;
  color: var(--ink);
}
.actions {
  flex-wrap: wrap;
  padding: 0 10px 8px 10px;
  justify-content: flex-end;
  transition: opacity var(--dur-fast) var(--ease-out);
}
@media (hover: hover) {
  .subtitles li .actions { opacity: 0; }
  .subtitles li:is(:hover, :focus-within, .active) .actions { opacity: 1; }
}
.follow-btn {
  font-size: var(--text-xs);
  color: var(--accent);
  font-weight: 600;
}
.actions :deep(.link) {
  font-size: var(--text-xs);
  color: var(--subtle);
}
.actions :deep(.link:hover) {
  color: var(--accent);
}
.error {
  margin: 0 10px 8px;
}
.subtitles li:hover { background: var(--canvas); }
.subtitles li.active {
  background: var(--accent-soft);
  border-left-color: var(--accent);
}
.active .text { color: var(--ink); font-weight: 600; }
.active .timestamp {
  background: var(--accent);
  color: var(--paper);
}
@media (prefers-reduced-motion: reduce) {
  .subtitles li { transition: none; }
}
</style>
