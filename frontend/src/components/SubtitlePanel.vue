<script setup lang="ts">
import { computed } from 'vue'

import PlayerSidePanel from './PlayerSidePanel.vue'
import { formatSubtitleTime, useSubtitlePanel, type SubtitlePanelProps } from '../useSubtitlePanel'

const props = defineProps<SubtitlePanelProps>()
const emit = defineEmits<{ denied: [status: 401 | 403]; unavailable: [videoId: string] }>()
const { subtitles, state, activeId, locating, notice, positionError, load, locate } =
  useSubtitlePanel(props, status => emit('denied', status), id => emit('unavailable', id))

const meta = computed(() => state.value === 'ready' ? `共 ${subtitles.value.length} 条` : undefined)
const allGenerated = computed(() => subtitles.value.length > 0 && subtitles.value.every(item => item.ai_generated))
const rows = computed(() => subtitles.value.map(segment => ({
  segment,
  showSource: !allGenerated.value && segment.ai_generated,
})))

defineExpose({ reload: load })
</script>

<template>
  <PlayerSidePanel title="视频字幕">
    <template v-if="meta" #toolbar>
      <div class="subtitle-meta">
        <span v-if="allGenerated" class="source">
          <svg aria-hidden="true" width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5">
            <circle cx="8" cy="8" r="6.5" />
            <path d="m4.8 8 2.1 2.1 4.3-4.4" />
          </svg>
          AI 生成，已人工确认
        </span>
        <span class="meta-right">
          <span>{{ meta }}</span>
          <button
            type="button"
            class="link refresh-btn"
            :disabled="state === 'loading'"
            @click="load()"
          >刷新</button>
        </span>
      </div>
    </template>

    <p v-if="state === 'loading'" class="state message" role="status">正在加载视频字幕…</p>
    <div v-else-if="state !== 'ready'" class="message" role="alert">
      <p>{{ notice }}</p>
      <button v-if="state === 'failed'" type="button" class="secondary" @click="load()">重新加载</button>
    </div>
    <template v-else>
      <p v-if="notice" class="hint message" role="status">{{ notice }}</p>
      <p v-if="!subtitles.length" class="empty message" role="status">当前视频暂无字幕</p>
      <ol v-else class="subtitles" aria-label="当前视频字幕">
        <li
          v-for="{ segment, showSource } in rows"
          :key="segment.segment_id"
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
            <span class="timestamp">{{ segment.segment_id === locating ? '定位中…' : formatSubtitleTime(segment.start_seconds) }}</span>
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
}
.subtitles li {
  border-radius: var(--radius);
}
.subtitles li + li {
  margin-top: var(--s1);
}
.jump {
  width: 100%;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: start;
  gap: var(--s2);
  padding: var(--s2) var(--s3);
  border-radius: var(--radius);
  text-align: left;
  font-size: var(--text-sm);
}
.timestamp {
  flex: none;
  padding: 0 var(--s1);
  border-radius: var(--radius-sm);
  font: 600 var(--text-xs)/1.7 var(--mono);
  font-variant-numeric: tabular-nums;
  color: var(--accent);
  white-space: nowrap;
}
.text {
  min-width: 0;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  line-height: 1.55;
}
.actions {
  flex-wrap: wrap;
  padding: 0 var(--s3) var(--s2) var(--s3);
}
.actions :deep(.link) {
  font-size: var(--text-xs);
}
.error {
  margin: 0 var(--s3) var(--s2);
}
.subtitles li:hover { background: var(--canvas); }
.subtitles li.active { background: var(--accent-soft); }
.jump:hover, .active .jump { color: var(--accent); }
.active .text { color: var(--ink); font-weight: 600; }
.active .timestamp {
  background: var(--accent);
  color: var(--paper);
}
</style>
