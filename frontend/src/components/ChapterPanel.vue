<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { PublishedChapter } from '../chapterApi'
import PlayerSidePanel from './PlayerSidePanel.vue'
import { formatChapterTime, useChapterNavigation, type ChapterPanelProps } from '../useChapterNavigation'

const props = defineProps<ChapterPanelProps>()
const emit = defineEmits<{
  denied: [status: 401 | 403]
  unavailable: [videoId: string]
  'chapters-change': [items: PublishedChapter[]]
}>()
const { chapters, state, activeId, locating, notice, positionError, load, locate, cancelLocate } =
  useChapterNavigation(props, status => emit('denied', status), id => emit('unavailable', id))
const meta = computed(() => state.value === 'ready' ? `共 ${chapters.value.length} 章` : undefined)
const allGenerated = computed(() => chapters.value.length > 0 && chapters.value.every(item => item.ai_generated))
const rows = computed(() => chapters.value.map(chapter => {
  const text = [...chapter.summary]
  const preview = text.length > 80 ? text.slice(0, 80).join('') + '…' : null
  return { chapter, preview, showSource: !allGenerated.value && chapter.ai_generated }
}))
const expanded = ref(new Set<string>())
watch(chapters, items => {
  expanded.value.clear()
  if (state.value === 'ready') emit('chapters-change', items)
})

function toggleSummary(id: string) {
  if (expanded.value.has(id)) expanded.value.delete(id)
  else expanded.value.add(id)
}

defineExpose({ reload: load, locate, cancelLocate })
</script>

<template>
  <PlayerSidePanel title="章节目录">
    <template v-if="meta" #toolbar>
      <div class="chapter-meta">
        <span v-if="allGenerated" class="source">
          <svg aria-hidden="true" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6">
            <circle cx="8" cy="8" r="6.5" />
            <path d="m4.8 8 2.1 2.1 4.3-4.4" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          AI 生成，已人工确认
        </span>
        <span class="tabular">{{ meta }}</span>
      </div>
    </template>

    <div v-if="state === 'loading'" class="sk-list" role="status" aria-label="正在加载章节目录">
      <div v-for="n in 4" :key="n" class="sk-chapter" aria-hidden="true">
        <div class="skeleton sk-dot"></div>
        <div class="sk-lines">
          <div class="skeleton sk-title"></div>
          <div class="skeleton sk-desc"></div>
        </div>
      </div>
    </div>
    <div v-else-if="state !== 'ready'" class="message" role="alert">
      <p>{{ notice }}</p>
      <button v-if="state === 'failed'" type="button" class="secondary" @click="load()">重新加载</button>
    </div>
    <template v-else>
      <p v-if="notice" class="hint message" role="status">{{ notice }}</p>
      <p v-if="!chapters.length" class="empty message" role="status">当前视频暂无章节</p>
      <ol v-else class="chapters" aria-label="当前视频章节">
        <li v-for="{ chapter, preview, showSource } in rows" :key="chapter.chapter_id" :class="{ active: chapter.chapter_id === activeId }">
          <button
            type="button"
            class="jump"
            :aria-current="chapter.chapter_id === activeId ? 'true' : undefined"
            :aria-busy="chapter.chapter_id === locating"
            :aria-label="`跳转到${chapter.title}，${formatChapterTime(chapter.start_seconds)}`"
            :aria-describedby="`chapter-summary-${chapter.chapter_id}`"
            @click="locate(chapter.chapter_id)"
          >
            <span class="marker" aria-hidden="true"></span>
            <span class="title">{{ chapter.title }}</span>
            <span class="timestamp tabular">{{ chapter.chapter_id === locating ? '定位中…' : formatChapterTime(chapter.start_seconds) }}</span>
            <span :id="`chapter-summary-${chapter.chapter_id}`" class="summary">
              {{ preview && !expanded.has(chapter.chapter_id) ? preview : chapter.summary }}
            </span>
          </button>
          <div v-if="preview || showSource || $slots.feedback" class="actions">
            <button
              v-if="preview" type="button" class="link"
              :aria-expanded="expanded.has(chapter.chapter_id)"
              :aria-controls="`chapter-summary-${chapter.chapter_id}`"
              @click="toggleSummary(chapter.chapter_id)"
            >{{ expanded.has(chapter.chapter_id) ? '收起摘要' : '展开摘要' }}</button>
            <span v-if="showSource" class="source">AI 生成，已人工确认</span>
            <slot name="feedback" :chapter="chapter" />
          </div>
          <div v-if="positionError?.id === chapter.chapter_id" class="error" role="alert">
            {{ positionError.message }}
            <button v-if="positionError.retryable" type="button" class="link" @click="locate(chapter.chapter_id)">重试</button>
          </div>
        </li>
      </ol>
    </template>
  </PlayerSidePanel>
</template>

<style scoped>
.chapter-meta, .source, .actions {
  display: flex;
  align-items: center;
  gap: var(--s2);
}
.chapter-meta, .source { font-size: var(--text-xs); color: var(--muted); }
.chapter-meta > :last-child { margin-left: auto; }
.source svg { color: var(--success); flex: none; }
.sk-list {
  display: grid;
  gap: 14px;
  padding: var(--s4);
}
.sk-chapter {
  display: grid;
  grid-template-columns: 12px minmax(0, 1fr);
  gap: 10px;
  align-items: start;
}
.sk-dot { width: 10px; height: 10px; border-radius: 50%; margin-top: 4px; }
.sk-lines { display: grid; gap: 6px; }
.sk-title { height: 14px; width: 65%; }
.sk-desc { height: 11px; width: 92%; }
.message {
  display: grid;
  justify-items: center;
  gap: var(--s3);
  padding: var(--s6) var(--s4);
  text-align: center;
  font-size: var(--text-sm);
}
.chapters { list-style: none; margin: 0; padding: var(--s2); display: grid; gap: 2px; }
.chapters li {
  position: relative;
  border-radius: var(--radius);
  transition: background-color var(--dur-fast) var(--ease-out);
}
.chapters li:not(:last-child)::after {
  content: '';
  position: absolute;
  left: 19px;
  top: 31px;
  bottom: -14px;
  border-left: 1px solid var(--rule-strong);
  pointer-events: none;
}
.jump {
  width: 100%;
  display: grid;
  grid-template-columns: 15px minmax(0, 1fr) auto;
  align-items: start;
  gap: var(--s1) var(--s2);
  padding: var(--s3);
  border-radius: var(--radius);
  text-align: left;
  font-size: var(--text-sm);
  font-weight: 600;
}
.marker {
  position: relative;
  z-index: 1;
  justify-self: center;
  margin-top: 5px;
  width: 10px;
  height: 10px;
  border-radius: 50%;
  border: 2px solid var(--control-line);
  background: var(--paper);
  transition: background-color var(--dur-fast) var(--ease-out), border-color var(--dur-fast) var(--ease-out), box-shadow var(--dur-fast) var(--ease-out);
}
.title { overflow-wrap: anywhere; text-wrap: balance; color: var(--ink); }
.timestamp {
  padding: 1px 6px;
  border-radius: var(--radius-sm);
  font: 600 var(--text-xs)/1.5 var(--mono);
  color: var(--accent);
  background: var(--accent-soft);
}
.summary {
  grid-column: 2 / -1;
  overflow-wrap: anywhere;
  color: var(--muted);
  font-size: var(--text-xs);
  font-weight: 400;
  line-height: 1.62;
}
.actions { flex-wrap: wrap; padding: 0 var(--s3) var(--s3) 35px; }
.error { margin: 0 var(--s3) var(--s2) 35px; }
.actions .link, .actions :deep(.link) { font-size: var(--text-xs); }
.chapters li:hover { background: var(--canvas); }
.chapters li.active {
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-border);
}
.active .title { color: var(--accent-hover); }
.active .marker {
  background: var(--accent);
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--paper);
}
.active .timestamp {
  background: var(--accent);
  color: var(--paper);
}
@media (prefers-reduced-motion: reduce) {
  .chapters li, .marker { transition: none; }
}
</style>
