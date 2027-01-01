<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'

import type { PublishedCourseVideo } from '../api'
import {
  computeScrollAdjustment,
  formatPlaylistItemAriaLabel,
  formatVideoDuration,
  getPlaybackStatusDisplay,
  nextPlaylistIndex,
  type PlaybackStatus,
} from '../studentPlayer'

const props = defineProps<{
  videos: PublishedCourseVideo[]
  selectedVideoId: string | null
  playbackStatus?: PlaybackStatus
}>()

const emit = defineEmits<{
  select: [video: PublishedCourseVideo]
}>()

const listEl = ref<HTMLOListElement | null>(null)
const currentStatus = computed<PlaybackStatus>(() => props.playbackStatus ?? 'idle')
const statusDisplay = computed(() => getPlaybackStatusDisplay(currentStatus.value))

function getItemButtons(): HTMLButtonElement[] {
  if (!listEl.value) return []
  return Array.from(listEl.value.querySelectorAll<HTMLButtonElement>('button[data-video-id]'))
}

function findScrollContainer(element: HTMLElement): HTMLElement | null {
  let parent = element.parentElement
  while (parent) {
    const overflowY = window.getComputedStyle(parent).overflowY
    if (overflowY === 'auto' || overflowY === 'scroll') return parent
    parent = parent.parentElement
  }
  return null
}

function keepItemVisibleInPanel(target: HTMLElement): void {
  const container = findScrollContainer(target)
  if (!container) return
  const containerRect = container.getBoundingClientRect()
  const itemRect = target.getBoundingClientRect()
  const delta = computeScrollAdjustment(
    itemRect.top - containerRect.top,
    itemRect.bottom - containerRect.top,
    containerRect.height,
    8,
  )
  if (delta !== 0) {
    container.scrollTop += delta
  }
}

function keepItemVisibleInViewport(target: HTMLElement): void {
  const viewportHeight = Math.min(
    window.innerHeight,
    document.documentElement.clientHeight || window.innerHeight,
  )
  const rect = target.getBoundingClientRect()
  const delta = computeScrollAdjustment(rect.top, rect.bottom, viewportHeight, 12)
  if (delta !== 0) {
    window.scrollBy(0, delta)
  }
}

function handleKeydown(event: KeyboardEvent, index: number): void {
  const targetIndex = nextPlaylistIndex(index, props.videos.length, event.key)
  if (targetIndex === null) return
  event.preventDefault()
  const button = getItemButtons()[targetIndex]
  if (!button) return
  button.focus({ preventScroll: true })
  keepItemVisibleInPanel(button)
  keepItemVisibleInViewport(button)
}

watch(() => props.selectedVideoId, async (videoId) => {
  if (!videoId) return
  await nextTick()
  const active = getItemButtons().find(button => button.dataset.videoId === videoId)
  if (active) keepItemVisibleInPanel(active)
})
</script>

<template>
  <ol ref="listEl" class="playlist" aria-label="已发布课程视频合集">
    <li v-for="(video, index) in videos" :key="video.id" class="playlist-row">
      <button
        type="button"
        class="playlist-item"
        :class="{
          active: selectedVideoId === video.id,
          failed: selectedVideoId === video.id && currentStatus === 'failed',
        }"
        :data-video-id="video.id"
        :aria-current="selectedVideoId === video.id ? 'true' : undefined"
        :aria-label="formatPlaylistItemAriaLabel(video.title, selectedVideoId === video.id, currentStatus)"
        @click="emit('select', video)"
        @keydown="handleKeydown($event, index)"
      >
        <span class="item-index" aria-hidden="true">
          <svg v-if="selectedVideoId === video.id && currentStatus === 'failed'" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8">
            <circle cx="8" cy="8" r="6" />
            <path d="M8 5v3.5m0 2.2h.01" />
          </svg>
          <svg v-else-if="selectedVideoId === video.id && currentStatus === 'paused'" width="14" height="14" viewBox="0 0 16 16" fill="currentColor">
            <rect x="4" y="3.2" width="2.8" height="9.6" rx="0.8" />
            <rect x="9.2" y="3.2" width="2.8" height="9.6" rx="0.8" />
          </svg>
          <svg v-else-if="selectedVideoId === video.id && currentStatus === 'ended'" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M3.5 8.5 6.5 11.5 12.5 4.8" />
          </svg>
          <svg v-else-if="selectedVideoId === video.id" width="14" height="14" viewBox="0 0 16 16" fill="currentColor">
            <path d="M4 3.2v9.6L12.5 8 4 3.2z" />
          </svg>
          <template v-else>{{ String(index + 1).padStart(2, '0') }}</template>
        </span>
        <span class="item-main">
          <span class="item-title">{{ video.title }}</span>
          <span v-if="selectedVideoId === video.id || formatVideoDuration(video.durationSeconds) !== null"
                class="item-meta">
            <span v-if="selectedVideoId === video.id" class="badge" :data-status="currentStatus">
              {{ statusDisplay.playlistLabel }}
            </span>
            <span v-if="formatVideoDuration(video.durationSeconds) !== null" class="duration">
              {{ formatVideoDuration(video.durationSeconds) }}
            </span>
          </span>
        </span>
      </button>
    </li>
  </ol>
</template>

<style scoped>
.playlist {
  list-style: none;
  margin: 0;
  padding: var(--s2);
  display: grid;
  gap: 4px;
}
.playlist-row {
  min-width: 0;
}
.playlist-item {
  width: 100%;
  display: flex;
  align-items: flex-start;
  gap: var(--s3);
  padding: 10px 12px;
  border-radius: var(--radius);
  border: 1px solid transparent;
  text-align: left;
  transition: background-color var(--dur-fast) var(--ease-out), border-color var(--dur-fast) var(--ease-out), box-shadow var(--dur-fast) var(--ease-out);
}
.playlist-item:hover {
  background: var(--canvas);
  border-color: var(--rule);
}
.playlist-item.active {
  background: var(--accent-soft);
  border-color: var(--accent-border);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.7);
}
.playlist-item.failed {
  background: var(--error-soft);
  border-color: rgba(180, 35, 56, 0.35);
}
.item-index {
  flex: none;
  width: 24px;
  height: 24px;
  margin-top: 1px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-sm);
  background: var(--surface);
  color: var(--muted);
  font: 600 var(--text-xs)/1 var(--mono);
  font-variant-numeric: tabular-nums;
}
.playlist-item.active .item-index {
  background: var(--accent);
  color: var(--paper);
}
.playlist-item.failed .item-index {
  background: var(--error);
  color: var(--paper);
}
.item-main {
  flex: 1 1 auto;
  min-width: 0;
  display: grid;
  gap: var(--s1);
}
.item-title {
  font-size: var(--text-sm);
  font-weight: 600;
  line-height: 1.45;
  color: var(--ink);
  overflow-wrap: anywhere;
}
.playlist-item.active .item-title {
  color: var(--accent);
}
.playlist-item.failed .item-title {
  color: var(--error);
}
.playlist-item.active .badge {
  background: var(--paper);
}
.playlist-item.active .badge[data-status="loading"],
.playlist-item.active .badge[data-status="playing"] {
  color: var(--processing);
}
.playlist-item.active .badge[data-status="paused"] {
  color: var(--muted);
}
.playlist-item.active .badge[data-status="ended"] {
  color: var(--success);
  background: var(--success-soft);
}
.playlist-item.active .badge[data-status="failed"] {
  color: var(--error);
}
.item-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--s2);
}
.duration {
  color: var(--muted);
  font: var(--text-xs)/1.3 var(--mono);
  font-variant-numeric: tabular-nums;
}
@media (prefers-reduced-motion: reduce) {
  .playlist-item { transition: none; }
}
</style>
