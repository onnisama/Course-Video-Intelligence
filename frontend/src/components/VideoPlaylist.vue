<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'

import type { PublishedCourseVideo } from '../api'
import { formatVideoDuration, nextPlaylistIndex } from '../studentPlayer'

const props = defineProps<{
  videos: PublishedCourseVideo[]
  selectedVideoId: string | null
  playbackFailed?: boolean
}>()

const emit = defineEmits<{
  select: [video: PublishedCourseVideo]
}>()

const listEl = ref<HTMLOListElement | null>(null)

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
  const padding = 8
  if (itemRect.top < containerRect.top) {
    container.scrollTop -= (containerRect.top - itemRect.top) + padding
  } else if (itemRect.bottom > containerRect.bottom) {
    container.scrollTop += (itemRect.bottom - containerRect.bottom) + padding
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
        :class="{ active: selectedVideoId === video.id, failed: selectedVideoId === video.id && playbackFailed }"
        :data-video-id="video.id"
        :aria-current="selectedVideoId === video.id ? 'true' : undefined"
        :aria-label="
          selectedVideoId === video.id
            ? (playbackFailed ? `播放失败 ${video.title}，点击重试` : `正在播放 ${video.title}`)
            : `播放 ${video.title}`
        "
        @click="emit('select', video)"
        @keydown="handleKeydown($event, index)"
      >
        <span class="item-index" aria-hidden="true">
          <svg v-if="selectedVideoId === video.id && !playbackFailed" width="14" height="14" viewBox="0 0 16 16" fill="currentColor">
            <path d="M4 3.2v9.6L12.5 8 4 3.2z" />
          </svg>
          <svg v-else-if="selectedVideoId === video.id && playbackFailed" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8">
            <circle cx="8" cy="8" r="6" />
            <path d="M8 5v3.5m0 2.2h.01" />
          </svg>
          <template v-else>{{ String(index + 1).padStart(2, '0') }}</template>
        </span>
        <span class="item-main">
          <span class="item-title">{{ video.title }}</span>
          <span v-if="selectedVideoId === video.id || formatVideoDuration(video.durationSeconds) !== null"
                class="item-meta">
            <span v-if="selectedVideoId === video.id" class="badge"
                  :data-status="playbackFailed ? 'failed' : 'processing'">
              {{ playbackFailed ? '播放失败' : '播放中' }}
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
  gap: var(--s1);
}
.playlist-row {
  min-width: 0;
}
.playlist-item {
  width: 100%;
  display: flex;
  align-items: flex-start;
  gap: var(--s3);
  padding: var(--s3);
  border-radius: var(--radius);
  border: 1px solid transparent;
  text-align: left;
  transition: background-color .15s ease, border-color .15s ease;
}
.playlist-item:hover {
  background: var(--canvas);
  border-color: var(--rule);
}
.playlist-item.active {
  background: var(--accent-soft);
  border-color: var(--accent);
}
.playlist-item.failed {
  background: var(--error-soft);
  border-color: var(--error);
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
