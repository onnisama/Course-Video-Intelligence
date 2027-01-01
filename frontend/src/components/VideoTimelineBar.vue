<script setup lang="ts">
import { computed, ref } from 'vue'

import type { PublishedChapter } from '../chapterApi'
import { formatPlaybackRate } from '../learningHelpers'
import type { SearchHit } from '../subtitleSearchApi'
import { buildChapterSegments, buildSearchHitPins } from '../timelineVisuals'
import { formatChapterTime } from '../useChapterNavigation'
import { formatHitTime } from '../useSubtitleSearch'

const props = defineProps<{
  chapters: readonly PublishedChapter[]
  hits: readonly SearchHit[]
  activeVideoId: string | null
  durationSeconds: number | null
  currentTime: number | null
  locatingChapterId?: string
  locatingSegmentId?: string
  hasSubtitles?: boolean
  ccEnabled?: boolean
  playbackRate?: number
}>()

const emit = defineEmits<{
  'select-chapter': [chapterId: string]
  'select-hit': [hit: SearchHit]
  'toggle-cc': []
  'cycle-rate': []
  'clear-hits': []
}>()

const hoveredChapterId = ref<string | null>(null)
const hoveredSegmentId = ref<string | null>(null)

const segments = computed(() => buildChapterSegments(
  props.chapters,
  props.durationSeconds,
  props.currentTime,
))

const pins = computed(() => buildSearchHitPins(
  props.hits,
  props.activeVideoId,
  props.durationSeconds,
))

const hitBySegmentId = computed(() => {
  const map = new Map<string, SearchHit>()
  for (const hit of props.hits) map.set(hit.segment_id, hit)
  return map
})

const activeSegment = computed(() => segments.value.find(seg => seg.active) ?? null)
const hoveredSegment = computed(() => segments.value.find(seg => seg.id === hoveredChapterId.value) ?? null)
const hoveredPin = computed(() => pins.value.find(pin => pin.segmentId === hoveredSegmentId.value) ?? null)

const hasTrack = computed(() => segments.value.length > 0 || pins.value.length > 0)
const playheadPct = computed(() => {
  if (props.durationSeconds === null || props.durationSeconds <= 0 || props.currentTime === null) return 0
  return Math.max(0, Math.min(100, (props.currentTime / props.durationSeconds) * 100))
})

function handlePinClick(segmentId: string) {
  const hit = hitBySegmentId.value.get(segmentId)
  if (hit) emit('select-hit', hit)
}

function clampBubbleLeft(pct: number): string {
  return `${Math.max(14, Math.min(86, pct))}%`
}
</script>

<template>
  <div class="timeline-shell" :class="{ compact: !hasTrack }">
    <div v-if="hasTrack" class="track-area">
      <!-- Floating preview tooltip for hovered chapter or search hit -->
      <div
        v-if="hoveredPin"
        class="preview-bubble pin-bubble"
        :style="{ left: clampBubbleLeft(hoveredPin.leftPct) }"
        role="tooltip"
      >
        <div class="bubble-head">
          <span class="pin-label">搜索命中</span>
          <span class="bubble-time tabular">{{ formatHitTime(hoveredPin.startSeconds) }}</span>
        </div>
        <p class="bubble-text">{{ hoveredPin.text }}</p>
      </div>
      <div
        v-else-if="hoveredSegment"
        class="preview-bubble"
        :style="{ left: clampBubbleLeft(hoveredSegment.leftPct + hoveredSegment.widthPct / 2) }"
        role="tooltip"
      >
        <div class="bubble-head">
          <strong>{{ hoveredSegment.title }}</strong>
          <span class="bubble-time tabular">
            {{ formatChapterTime(hoveredSegment.startSeconds) }} – {{ formatChapterTime(hoveredSegment.endSeconds) }}
          </span>
        </div>
        <p class="bubble-text">{{ hoveredSegment.summary }}</p>
      </div>

      <!-- Search hit amber anchor pins -->
      <div v-if="pins.length" class="pins-layer" aria-label="当前视频字幕搜索命中锚点">
        <button
          v-for="pin in pins"
          :key="pin.segmentId"
          type="button"
          class="hit-pin"
          :class="{ locating: locatingSegmentId === pin.segmentId }"
          :style="{ left: `${pin.leftPct}%` }"
          :aria-label="`跳转到搜索命中 ${formatHitTime(pin.startSeconds)}：${pin.text}`"
          @mouseenter="hoveredSegmentId = pin.segmentId"
          @mouseleave="hoveredSegmentId = null"
          @focus="hoveredSegmentId = pin.segmentId"
          @blur="hoveredSegmentId = null"
          @click="handlePinClick(pin.segmentId)"
        >
          <span class="pin-dot" aria-hidden="true"></span>
        </button>
      </div>

      <!-- Segmented chapter track -->
      <div class="segments-rail" role="group" aria-label="视频章节分段导航">
        <template v-if="segments.length">
          <button
            v-for="seg in segments"
            :key="seg.id"
            type="button"
            class="seg-btn"
            :class="{ active: seg.active, locating: locatingChapterId === seg.id }"
            :style="{ left: `${seg.leftPct}%`, width: `calc(${seg.widthPct}% - 2px)` }"
            :aria-label="`跳转到章节 ${seg.title}（${formatChapterTime(seg.startSeconds)}）`"
            @mouseenter="hoveredChapterId = seg.id"
            @mouseleave="hoveredChapterId = null"
            @focus="hoveredChapterId = seg.id"
            @blur="hoveredChapterId = null"
            @click="emit('select-chapter', seg.id)"
          >
            <span class="seg-track">
              <span class="seg-fill" :style="{ width: `${seg.progressPct}%` }"></span>
            </span>
          </button>
        </template>
        <div v-else class="fallback-rail" aria-hidden="true">
          <span class="seg-fill" :style="{ width: `${playheadPct}%` }"></span>
        </div>
        <span
          v-if="currentTime !== null && durationSeconds && durationSeconds > 0"
          class="playhead"
          :style="{ left: `${playheadPct}%` }"
          aria-hidden="true"
        ></span>
      </div>
    </div>

    <div class="timeline-foot">
      <div class="foot-status">
        <template v-if="activeSegment">
          <span class="chapter-indicator" aria-hidden="true"></span>
          <span class="chapter-name">{{ activeSegment.title }}</span>
        </template>
        <span v-else-if="segments.length" class="chapter-muted tabular">共 {{ segments.length }} 章 · 点击轨道跳转</span>
        <span v-else-if="activeVideoId" class="chapter-muted">暂无章节分段</span>
        <span v-else class="chapter-muted">选择视频后显示章节分段与搜索锚点</span>
        <span v-if="pins.length" class="pin-summary tabular">
          <span class="amber-dot" aria-hidden="true"></span>
          {{ pins.length }} 处命中
          <button type="button" class="pin-clear" aria-label="清除搜索锚点" @click="emit('clear-hits')">清除</button>
        </span>
      </div>
      <div class="foot-controls">
        <button
          v-if="hasSubtitles"
          type="button"
          class="player-chip"
          :class="{ active: ccEnabled }"
          :aria-pressed="ccEnabled"
          title="开启或关闭画面字幕（CC）"
          @click="emit('toggle-cc')"
        >CC</button>
        <button
          v-if="playbackRate !== undefined"
          type="button"
          class="player-chip tabular"
          :aria-label="`当前倍速 ${formatPlaybackRate(playbackRate)}，点击切换`"
          title="切换播放倍速"
          @click="emit('cycle-rate')"
        >{{ formatPlaybackRate(playbackRate) }}</button>
        <div class="shortcuts" aria-label="快捷操作提示">
          <span><kbd>/</kbd> 搜索</span>
          <span><kbd>Space</kbd> 播停</span>
          <span><kbd>←</kbd><kbd>→</kbd> 步进</span>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.timeline-shell {
  flex: none;
  background: var(--stage-bg);
  color: rgba(255, 255, 255, 0.86);
  padding: 10px 16px 10px;
  border-top: 1px solid rgba(255, 255, 255, 0.08);
  display: grid;
  gap: 8px;
}
.timeline-shell.compact {
  padding-block: 8px;
}
.track-area {
  position: relative;
  padding-top: 12px;
}
.pins-layer {
  position: absolute;
  top: 0;
  inset-inline: 0;
  height: 14px;
  pointer-events: none;
}
.hit-pin {
  position: absolute;
  top: 0;
  transform: translateX(-50%);
  width: 18px;
  height: 18px;
  display: grid;
  place-items: center;
  pointer-events: auto;
  z-index: 3;
  border-radius: 50%;
}
.hit-pin:focus-visible {
  box-shadow: 0 0 0 2px var(--stage-bg), 0 0 0 4px #f59e0b;
}
.pin-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: #f59e0b;
  box-shadow: 0 0 0 2px var(--stage-bg), 0 1px 4px rgba(0, 0, 0, 0.5);
  transition: transform var(--dur-fast) var(--ease-out), background-color var(--dur-fast) var(--ease-out);
}
.hit-pin:hover .pin-dot,
.hit-pin:focus-visible .pin-dot {
  transform: scale(1.38);
  background: #fbbf24;
}
.hit-pin.locating .pin-dot {
  animation: pulse-pin 0.9s ease-in-out infinite;
}
@keyframes pulse-pin {
  50% { transform: scale(1.45); opacity: .7; }
}
.segments-rail {
  position: relative;
  height: 18px;
  display: flex;
  align-items: center;
}
.seg-btn {
  position: absolute;
  top: 0;
  height: 18px;
  display: flex;
  align-items: center;
  border-radius: 4px;
}
.seg-btn:focus-visible {
  box-shadow: 0 0 0 2px #60a5fa;
  z-index: 2;
}
.seg-track {
  display: block;
  width: 100%;
  height: 6px;
  border-radius: 3px;
  background: rgba(255, 255, 255, 0.2);
  overflow: hidden;
  transition: height var(--dur-fast) var(--ease-out), background-color var(--dur-fast) var(--ease-out);
}
.seg-btn:hover .seg-track,
.seg-btn:focus-visible .seg-track {
  height: 9px;
  background: rgba(255, 255, 255, 0.3);
}
.seg-btn.active .seg-track {
  background: rgba(96, 165, 250, 0.32);
}
.seg-btn.locating .seg-track {
  background: rgba(96, 165, 250, 0.55);
}
.seg-fill {
  display: block;
  height: 100%;
  background: #3b82f6;
  border-radius: inherit;
  transition: width 160ms linear;
}
.seg-btn.active .seg-fill {
  background: #60a5fa;
}
.fallback-rail {
  width: 100%;
  height: 5px;
  border-radius: 3px;
  background: rgba(255, 255, 255, 0.16);
  overflow: hidden;
}
.playhead {
  position: absolute;
  top: 2px;
  width: 2px;
  height: 14px;
  border-radius: 2px;
  background: #fff;
  transform: translateX(-50%);
  pointer-events: none;
  box-shadow: 0 0 4px rgba(0, 0, 0, 0.6);
}
.preview-bubble {
  position: absolute;
  bottom: calc(100% + 6px);
  transform: translateX(-50%);
  width: max-content;
  max-width: min(320px, 78vw);
  padding: 9px 12px;
  border-radius: var(--radius);
  background: rgba(17, 24, 39, 0.96);
  border: 1px solid rgba(255, 255, 255, 0.14);
  box-shadow: 0 12px 28px rgba(0, 0, 0, 0.42);
  color: #f9fafb;
  pointer-events: none;
  z-index: 12;
  display: grid;
  gap: 4px;
}
.pin-bubble {
  border-color: rgba(245, 158, 11, 0.45);
}
.bubble-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  font-size: 0.78rem;
}
.bubble-head strong {
  font-weight: 600;
  color: #fff;
  overflow-wrap: anywhere;
}
.pin-label {
  color: #fbbf24;
  font-weight: 600;
}
.bubble-time {
  flex: none;
  font-family: var(--mono);
  font-size: 0.72rem;
  color: rgba(255, 255, 255, 0.68);
}
.bubble-text {
  margin: 0;
  font-size: 0.75rem;
  line-height: 1.45;
  color: rgba(255, 255, 255, 0.78);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  overflow-wrap: anywhere;
}
.timeline-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--s3);
  font-size: 0.75rem;
  color: rgba(255, 255, 255, 0.66);
  min-width: 0;
}
.foot-status {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.chapter-indicator {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #60a5fa;
}
.chapter-name {
  color: #f3f4f6;
  font-weight: 500;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.chapter-muted {
  color: rgba(255, 255, 255, 0.52);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.pin-summary {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 1px 7px;
  border-radius: var(--pill);
  background: rgba(245, 158, 11, 0.16);
  color: #fbbf24;
  font-weight: 600;
  font-size: 0.72rem;
}
.amber-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #f59e0b;
}
.pin-clear {
  margin-left: 2px;
  padding: 0 4px;
  border-radius: 4px;
  color: rgba(255, 255, 255, 0.72);
  font-size: 0.68rem;
  font-weight: 500;
}
.pin-clear:hover {
  background: rgba(255, 255, 255, 0.16);
  color: #fff;
}
.foot-controls {
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
}
.player-chip {
  padding: 2px 7px;
  border-radius: 5px;
  background: rgba(255, 255, 255, 0.1);
  border: 1px solid rgba(255, 255, 255, 0.16);
  color: rgba(255, 255, 255, 0.78);
  font: 600 0.7rem/1.3 var(--mono);
  transition: background-color var(--dur-fast) var(--ease-out), color var(--dur-fast) var(--ease-out), border-color var(--dur-fast) var(--ease-out);
}
.player-chip:hover {
  background: rgba(255, 255, 255, 0.18);
  color: #fff;
}
.player-chip.active {
  background: rgba(59, 130, 246, 0.34);
  border-color: #60a5fa;
  color: #fff;
}
.shortcuts {
  flex: none;
  display: flex;
  align-items: center;
  gap: 10px;
  color: rgba(255, 255, 255, 0.48);
  font-size: 0.72rem;
}
.shortcuts span {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}
.shortcuts kbd {
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(255, 255, 255, 0.1);
  border: 1px solid rgba(255, 255, 255, 0.14);
  font: 600 0.68rem/1.3 var(--mono);
  color: rgba(255, 255, 255, 0.78);
}
@media (max-width: 700px) {
  .timeline-shell { padding: 8px 12px; }
  .shortcuts { display: none; }
}
@media (prefers-reduced-motion: reduce) {
  .seg-track, .seg-fill, .pin-dot { transition: none; }
  .hit-pin.locating .pin-dot { animation: none; }
}
</style>
