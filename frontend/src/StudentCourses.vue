<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  ApiError,
  getCourseDetail,
  listPublishedVideos,
  publishedVideoPlaybackUrl,
  type PublishedCourseVideo,
} from './api'
import PlayerSidePanel from './components/PlayerSidePanel.vue'
import SubtitleSearchPanel from './components/SubtitleSearchPanel.vue'
import VideoPlaylist from './components/VideoPlaylist.vue'
import {
  computeSeekTarget,
  formatVideoDuration,
  getPlaybackStatusDisplay,
  resolveMediaPlaybackStatus,
  useStudentCoursePlayer,
} from './studentPlayer'

const props = defineProps<{ courseId: string; isCurrentSession: () => boolean }>()
const emit = defineEmits<{ 'session-expired': []; verified: [value: boolean] }>()

const mediaElements = ref<HTMLVideoElement[]>([])
const staging = ref<{ id: string; signal: AbortSignal }>()
const stageColumn = ref<HTMLElement | null>(null)
const sideColumn = ref<HTMLElement | null>(null)
const stoppedVideos = new WeakSet<HTMLVideoElement>()
const searching = ref(false)
const searchButton = ref<HTMLButtonElement>()
const fromSearch = ref(false)
let mediaCheck: AbortController | undefined

const {
  view,
  videos,
  selectedVideoId,
  selectedVideo,
  selectedIndex,
  playbackStatus,
  playbackFailed,
  loadCourse,
  denyAccess,
  updatePublished,
  markRefreshFailed,
  selectVideo,
  setPlaybackStatus,
  markPlaybackFailed,
  dispose,
} = useStudentCoursePlayer({
  getCourseDetail,
  listPublishedVideos,
  onSessionExpired: () => emit('session-expired'),
  onVerified: value => emit('verified', value),
})

// On retry the staging element can have the failed selection's ID, but it is not yet the active player.
const player = computed(() => playbackFailed.value
  ? undefined
  : mediaElements.value.find(el => el.dataset.videoId === selectedVideoId.value),
)
const mediaIds = computed(() => {
  const ids = selectedVideoId.value && !playbackFailed.value ? [selectedVideoId.value] : []
  if (staging.value && !ids.includes(staging.value.id)) ids.push(staging.value.id)
  return ids
})

const selectedDuration = computed(() =>
  selectedVideo.value ? formatVideoDuration(selectedVideo.value.durationSeconds) : null,
)

const stageStatusDisplay = computed(() => getPlaybackStatusDisplay(playbackStatus.value))

const playlistMeta = computed(() => {
  if (!videos.value.length) return ''
  return selectedIndex.value >= 0
    ? `${selectedIndex.value + 1} / ${videos.value.length}`
    : `共 ${videos.value.length} 条`
})

function isActiveVideoElement(videoEl: HTMLVideoElement): boolean {
  return videoEl === player.value && !stoppedVideos.has(videoEl)
}

function getActiveVideo(event: Event): HTMLVideoElement | null {
  const target = event.currentTarget
  if (!(target instanceof HTMLVideoElement)) return null
  return isActiveVideoElement(target) ? target : null
}

function stopCurrentPlayback(): void {
  const videoEl = player.value
  if (!videoEl) return
  stoppedVideos.add(videoEl)
  videoEl.pause()
  videoEl.removeAttribute('src')
  videoEl.load()
}

function reloadCourse(): void {
  mediaCheck?.abort()
  searching.value = false
  fromSearch.value = false
  stopCurrentPlayback()
  void loadCourse(props.courseId)
}

async function closeSearch() {
  searching.value = false
  await nextTick()
  searchButton.value?.focus({ preventScroll: true })
}

function handleDenied(status: 401 | 403) {
  mediaCheck?.abort()
  stopCurrentPlayback()
  searching.value = false
  denyAccess()
  if (status === 401) emit('session-expired')
}

function hasVideo(id: string) {
  return videos.value.some(video => video.id === id)
}

// Rechecking access belongs to the course, even when the search panel has already closed.
async function refreshVideos(hiddenId?: string) {
  mediaCheck?.abort()
  mediaCheck = new AbortController()
  const { signal } = mediaCheck
  if (hiddenId) {
    const remaining = videos.value.filter(video => video.id !== hiddenId)
    applyPlaylist(remaining.length ? remaining : null)
  }
  try {
    const published = await listPublishedVideos(props.courseId, signal)
    if (signal.aborted) return
    if (!props.isCurrentSession()) return handleDenied(401)
    applyPlaylist(published)
  } catch (failure) {
    if (signal.aborted) return
    if (failure instanceof ApiError && (failure.status === 401 || failure.status === 403)) {
      handleDenied(failure.status)
    } else {
      markRefreshFailed()
      throw failure
    }
  }
}

function applyPlaylist(published: PublishedCourseVideo[] | null) {
  if (selectedVideoId.value && !published?.some(video => video.id === selectedVideoId.value)) {
    stopCurrentPlayback()
  }
  updatePublished(published)
}

function waitForMetadata(media: HTMLVideoElement, signal: AbortSignal) {
  signal.throwIfAborted()
  if (media.error) throw new ApiError(503)
  if (media.readyState >= HTMLMediaElement.HAVE_METADATA) return
  return new Promise<void>((resolve, reject) => {
    const events = new AbortController()
    const timeout = setTimeout(failed, 15000)
    function finish() {
      clearTimeout(timeout)
      events.abort()
    }
    function failed() {
      finish()
      reject(new ApiError(503))
    }
    const settings = { signal: events.signal }
    media.addEventListener('loadedmetadata', () => { finish(); resolve() }, settings)
    media.addEventListener('error', failed, settings)
    signal.addEventListener('abort', failed, settings)
  })
}

// Keep the current video and its position until the new target has valid metadata.
async function openPosition(videoId: string, seconds: number, signal: AbortSignal) {
  const video = videos.value.find(item => item.id === videoId)
  if (!video) throw new ApiError(404)
  if (video.durationSeconds !== null && seconds >= video.durationSeconds) throw new ApiError(409)
  staging.value = { id: videoId, signal }
  try {
    await nextTick()
    signal.throwIfAborted()
    const media = mediaElements.value.find(el => el.dataset.videoId === videoId)
    if (!media) throw new ApiError(503)
    await waitForMetadata(media, signal)
    signal.throwIfAborted()
    if (!props.isCurrentSession()) throw new ApiError(401)
    if (!hasVideo(videoId) || stoppedVideos.has(media)) throw new ApiError(404)
    if (!Number.isFinite(media.duration) || seconds >= media.duration) throw new ApiError(409)
    media.pause()
    media.currentTime = seconds
    if (media !== player.value) {
      stopCurrentPlayback()
      fromSearch.value = true
      selectVideo(videoId)
    }
    setPlaybackStatus('paused')
  } finally {
    if (staging.value?.signal === signal) staging.value = undefined
  }
}

function handleSelectVideo(video: PublishedCourseVideo): void {
  if (selectedVideoId.value === video.id && !playbackFailed.value) return
  fromSearch.value = false
  stopCurrentPlayback()
  selectVideo(video.id)
}

function retrySelectedVideo(): void {
  if (!selectedVideo.value) return
  fromSearch.value = false
  stopCurrentPlayback()
  selectVideo(selectedVideo.value.id)
}

function syncPlaybackStateFromElement(videoEl: HTMLVideoElement): void {
  if (!isActiveVideoElement(videoEl)) return
  setPlaybackStatus(resolveMediaPlaybackStatus(videoEl))
}

function handlePlaybackPlay(event: Event): void {
  const videoEl = getActiveVideo(event)
  if (!videoEl) return
  setPlaybackStatus(resolveMediaPlaybackStatus(videoEl))
}

function handlePlaybackPlaying(event: Event): void {
  const videoEl = getActiveVideo(event)
  if (!videoEl || videoEl.paused || videoEl.ended) return
  setPlaybackStatus('playing')
}

function handlePlaybackWaiting(event: Event): void {
  const videoEl = getActiveVideo(event)
  if (!videoEl || videoEl.paused || videoEl.ended) return
  setPlaybackStatus('loading')
}

function handlePlaybackPause(event: Event): void {
  const videoEl = getActiveVideo(event)
  if (!videoEl) return
  setPlaybackStatus(videoEl.ended ? 'ended' : 'paused')
}

function handlePlaybackEnded(event: Event): void {
  const videoEl = getActiveVideo(event)
  if (!videoEl) return
  setPlaybackStatus('ended')
}

function handlePlaybackSeeked(event: Event): void {
  const videoEl = getActiveVideo(event)
  if (!videoEl) return
  syncPlaybackStateFromElement(videoEl)
}

function handlePlaybackReady(event: Event): void {
  const videoEl = getActiveVideo(event)
  if (!videoEl || playbackStatus.value !== 'loading') return
  if (videoEl.ended) {
    setPlaybackStatus('ended')
    return
  }
  if (!videoEl.paused) {
    if (videoEl.readyState >= 3) {
      setPlaybackStatus('playing')
    }
    return
  }
  if (fromSearch.value) {
    setPlaybackStatus('paused')
    return
  }
  // If browser policy blocks autoplay (including under preload="metadata"), reflect paused instead of staying loading.
  void Promise.resolve(videoEl.play()).catch(() => {
    if (isActiveVideoElement(videoEl) && playbackStatus.value === 'loading' && videoEl.paused && !videoEl.ended) {
      setPlaybackStatus('paused')
    }
  })
}

async function handlePlaybackError(event: Event) {
  const video = getActiveVideo(event)
  if (video) {
    stopCurrentPlayback()
    markPlaybackFailed()
  } else if (event.currentTarget instanceof HTMLVideoElement &&
             event.currentTarget.dataset.videoId !== staging.value?.id) {
    return
  }
  // A native media error does not tell us whether access was revoked.
  try {
    await refreshVideos()
  } catch {
    // Keep the player error and retry controls when the check itself is unavailable.
  }
}

function seekByDirection(direction: -1 | 1): boolean {
  const videoEl = player.value
  if (!videoEl || playbackFailed.value) return false
  const target = computeSeekTarget(videoEl.currentTime, videoEl.duration, direction)
  if (target === null) return false
  videoEl.currentTime = target
  return true
}

function isSeekShortcutTarget(target: EventTarget | null): boolean {
  if (target === null || target === window || target === document || target === document.body || target === document.documentElement) {
    return true
  }
  if (!(target instanceof HTMLElement)) return false
  if (target === player.value) return true
  const tag = target.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || tag === 'A' || target.isContentEditable) {
    return false
  }
  if (stageColumn.value?.contains(target)) return tag !== 'BUTTON'
  if (sideColumn.value?.contains(target)) return Boolean(target.closest('button.playlist-item'))
  return false
}

function handleSeekKeydown(event: KeyboardEvent): void {
  if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  if (!isSeekShortcutTarget(event.target)) return
  const direction = event.key === 'ArrowRight' ? 1 : -1
  if (seekByDirection(direction)) {
    event.preventDefault()
  }
}

watch(() => props.courseId, () => {
  reloadCourse()
})

onMounted(() => {
  reloadCourse()
  window.addEventListener('keydown', handleSeekKeydown)
})
onBeforeUnmount(() => {
  mediaCheck?.abort()
  window.removeEventListener('keydown', handleSeekKeydown)
  stopCurrentPlayback()
  dispose()
})
</script>

<template>
  <section class="student-page" aria-labelledby="student-course-title" :aria-busy="view.kind === 'loading'">
    <header v-if="!(view.kind === 'course' && view.videos && view.videos.length > 0)" class="course-head standalone-head">
      <div class="course-heading">
        <h1 id="student-course-title">{{ view.kind === 'course' ? view.course.title : '课程视频' }}</h1>
        <a class="link back" href="./">
          <svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M12.5 4.5 7 10l5.5 5.5" />
          </svg>
          返回我的课程
        </a>
      </div>
    </header>

    <div v-if="view.kind === 'loading'" class="state-card" role="status">
      <p class="state">正在加载课程…</p>
    </div>

    <div v-else-if="view.kind === 'unavailable'" class="state-card" role="alert">
      <h2>此课程当前不可访问</h2>
      <p class="hint">你已无权访问该课程，或当前账号没有学生权限。</p>
      <a class="secondary action-link" href="./">返回我的课程</a>
    </div>

    <div v-else-if="view.kind === 'error'" class="error retry-box" role="alert">
      <span>暂时无法加载课程，请稍后重试。</span>
      <button class="secondary" type="button" @click="reloadCourse">重试</button>
    </div>

    <template v-else-if="view.kind === 'course'">
      <div v-if="view.videoError" class="error retry-box" role="alert">
        <span>{{ view.videoUnavailable ? '该视频暂不可用，课程视频列表刷新失败。' : '课程视频暂不可用，请重试。' }}</span>
        <button class="secondary" type="button" @click="reloadCourse">
          {{ view.videoUnavailable ? '重新检查课程视频' : '重试' }}
        </button>
      </div>

      <div v-else-if="view.videos === null" class="state-card" role="status">
        <p class="state">{{ view.videoUnavailable ? '该视频暂不可用，正在重新检查课程视频…' : '正在加载已发布视频…' }}</p>
      </div>

      <div v-else-if="view.videos.length === 0" class="blank" role="status">
        <svg viewBox="0 0 144 96" width="144" fill="var(--paper)" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <ellipse cx="72" cy="82" rx="65" ry="8" fill="var(--surface)" stroke="none" />
          <rect x="28" y="18" width="88" height="54" rx="10" fill="var(--accent-soft)" />
          <path d="M64 36l20 11-20 11z" fill="currentColor" />
        </svg>
        <h2>{{ view.videoUnavailable || searching ? '该视频或内容暂不可用' : '暂无已发布视频' }}</h2>
        <p class="hint">这门课程还没有已发布的视频。教师发布后，你将在这里看到课程合集并在线观看。</p>
        <a class="secondary action-link" href="./">返回我的课程</a>
      </div>

      <div v-else class="player-layout">
        <header class="course-head layout-head">
          <div class="course-heading">
            <h1 id="student-course-title">{{ view.course.title }}</h1>
            <a class="link back" href="./">
              <svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <path d="M12.5 4.5 7 10l5.5 5.5" />
              </svg>
              返回我的课程
            </a>
          </div>
        </header>

        <section ref="stageColumn" class="stage-column" :aria-labelledby="selectedVideo ? 'student-video-title' : 'stage-empty-title'">
          <div class="stage-frame">
            <video
              v-for="id in mediaIds"
              v-show="selectedVideoId === id && !playbackFailed"
              :key="id"
              ref="mediaElements"
              :data-video-id="id"
              class="video-player"
              :src="publishedVideoPlaybackUrl(view.course.id, id)"
              controls
              :autoplay="id === selectedVideoId && !playbackFailed && !fromSearch"
              playsinline
              preload="metadata"
              aria-labelledby="student-video-title"
              @keydown="handleSeekKeydown"
              @loadedmetadata="handlePlaybackReady"
              @canplay="handlePlaybackReady"
              @play="handlePlaybackPlay"
              @playing="handlePlaybackPlaying"
              @waiting="handlePlaybackWaiting"
              @pause="handlePlaybackPause"
              @ended="handlePlaybackEnded"
              @seeked="handlePlaybackSeeked"
              @error="handlePlaybackError"
            />
            <div v-if="playbackFailed" class="stage-placeholder stage-error" role="alert">
              <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <circle cx="12" cy="12" r="9" />
                <path d="M12 8v5m0 3.2h.01" />
              </svg>
              <h3>这段视频暂时无法播放</h3>
              <p>视频可能已调整访问权限或暂时不可用。</p>
              <div class="stage-actions">
                <button class="primary" type="button" @click="reloadCourse">重新检查课程视频</button>
                <button class="secondary" type="button" @click="retrySelectedVideo">重试播放</button>
              </div>
            </div>

            <div v-else-if="!selectedVideo" class="stage-placeholder" role="status">
              <span class="stage-badge" aria-hidden="true">
                <svg width="28" height="28" viewBox="0 0 24 24" fill="currentColor">
                  <path d="M8 5.5v13l11-6.5-11-6.5z" />
                </svg>
              </span>
              <h2 v-if="view.videoUnavailable && !searching" id="stage-empty-title">该视频暂不可用，请选择其他视频</h2>
              <h2 v-else id="stage-empty-title">{{ searching ? '点击时间点查看讲解' : '请从课程合集选择视频' }}</h2>
              <p v-if="searching">展开上下文，查看命中字幕前后的讲解。</p>
              <p v-else>本课共有 {{ view.videos.length }} 条已发布视频，点击或使用方向键与回车即可开始播放。</p>
            </div>
          </div>

          <footer class="stage-bar">
            <template v-if="selectedVideo">
              <div class="now-playing">
                <span class="badge" :data-status="playbackStatus">
                  {{ stageStatusDisplay.stageLabel }}
                </span>
                <h2 id="student-video-title" class="video-title">{{ selectedVideo.title }}</h2>
              </div>
              <span v-if="selectedDuration !== null" class="video-duration">{{ selectedDuration }}</span>
            </template>
            <p v-else-if="searching" class="hint">可搜索本课 {{ view.videos.length }} 条已发布视频的字幕。</p>
            <p v-else class="hint">尚未选择视频，请从课程合集中选择任意一条开始观看。</p>
          </footer>
        </section>

        <div ref="sideColumn" class="side-column">
          <SubtitleSearchPanel
            v-if="searching"
            :key="view.course.id"
            :course-id="view.course.id"
            :is-current-session="isCurrentSession"
            :has-video="hasVideo"
            :refresh-videos="refreshVideos"
            :open-position="openPosition"
            @denied="handleDenied"
            @close="closeSearch"
          />
          <PlayerSidePanel v-else title="课程合集" heading-id="playlist-heading" :meta="playlistMeta">
            <template #header-extra>
              <button ref="searchButton" type="button" class="link back" @click="searching = true">
                <svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                  <circle cx="8" cy="8" r="6" /><path d="m13 13 5 5" />
                </svg>字幕搜索
              </button>
            </template>
            <VideoPlaylist
              :videos="view.videos"
              :selected-video-id="selectedVideoId"
              :playback-status="playbackStatus"
              @select="handleSelectVideo"
            />
          </PlayerSidePanel>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.student-page {
  min-width: 0;
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
}
.course-head {
  margin-bottom: var(--s4);
}
.layout-head {
  grid-column: 1 / -1;
  margin-bottom: 0;
}
.course-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--s2) var(--s4);
}
.course-heading h1 {
  flex: 1 1 18rem;
  font-size: var(--text-xl);
  letter-spacing: -.02em;
  overflow-wrap: anywhere;
}
.back {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: var(--s1);
  white-space: nowrap;
}
.state-card,
.blank {
  max-width: 760px;
  width: 100%;
  margin: var(--s6) auto 0;
  background: var(--paper);
  border: var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow);
  text-align: center;
  padding: clamp(var(--s8), 8vh, 80px) var(--s6);
}
.state-card h2,
.blank h2 {
  margin-bottom: var(--s2);
}
.blank svg {
  color: var(--accent);
  margin-bottom: var(--s4);
}
.action-link {
  margin-top: var(--s5);
  text-decoration: none;
}
.retry-box {
  max-width: 760px;
  width: 100%;
  margin: var(--s6) auto 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--s3);
}
.player-layout {
  flex: 1 1 auto;
  display: grid;
  grid-template-columns: minmax(0, 1fr) clamp(300px, 22vw, 440px);
  grid-template-rows: auto minmax(auto, 1fr);
  gap: var(--s3) var(--s5);
  align-items: stretch;
  min-width: 0;
}
.stage-column {
  min-width: 0;
  display: flex;
  flex-direction: column;
  background: var(--paper);
  border: var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow);
}
.stage-frame {
  position: relative;
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  min-height: clamp(240px, 44svh, 320px);
  width: 100%;
  background: var(--ink);
  border-radius: calc(var(--radius-lg) - 1px) calc(var(--radius-lg) - 1px) 0 0;
  overflow: hidden;
}
.video-player {
  position: absolute;
  inset: 0;
  display: block;
  width: 100%;
  height: 100%;
  object-fit: contain;
  background: var(--ink);
}
.video-player:focus-visible {
  outline: var(--focus);
  outline-offset: -3px;
}
.stage-placeholder {
  width: 100%;
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  gap: var(--s3);
  padding: var(--s6);
  background: linear-gradient(155deg, var(--canvas), var(--accent-soft));
  color: var(--ink);
}
.stage-placeholder h2,
.stage-placeholder h3 {
  font-size: var(--text-lg);
}
.stage-placeholder p {
  max-width: 44ch;
  color: var(--muted);
  font-size: var(--text-sm);
}
.stage-badge {
  width: 60px;
  height: 60px;
  border-radius: var(--pill);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--paper);
  color: var(--accent);
  border: var(--border);
  box-shadow: var(--shadow);
}
.stage-error {
  background: var(--error-soft);
  color: var(--error);
}
.stage-error p {
  color: var(--ink);
}
.stage-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: var(--s3);
  margin-top: var(--s2);
}
.stage-bar {
  flex: none;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--s4);
  padding: var(--s4) var(--s5);
  border-top: var(--border);
  min-height: 60px;
}
.now-playing {
  flex: 1 1 auto;
  display: flex;
  align-items: flex-start;
  gap: var(--s3);
  min-width: 0;
}
.now-playing .badge {
  flex: none;
  margin-top: 2px;
}
.stage-bar .badge[data-status="loading"],
.stage-bar .badge[data-status="playing"] {
  color: var(--processing);
  background: var(--processing-soft);
}
.stage-bar .badge[data-status="ended"] {
  color: var(--success);
  background: var(--success-soft);
}
.video-title {
  flex: 1 1 auto;
  min-width: 0;
  font-size: var(--text-base);
  font-weight: 700;
  overflow-wrap: anywhere;
}
.video-duration {
  flex: none;
  color: var(--muted);
  font: var(--text-sm)/1.5 var(--mono);
  font-variant-numeric: tabular-nums;
}
.side-column {
  position: relative;
  min-width: 0;
}
.side-column > :deep(.side-panel) {
  position: absolute;
  inset: 0;
}
@media (prefers-reduced-motion: no-preference) {
  .blank,
  .state-card {
    animation: fade-in .2s ease-out;
  }
  @keyframes fade-in {
    from { opacity: 0; transform: translateY(var(--s2)); }
  }
}
@media (max-width: 960px) {
  .player-layout {
    flex: none;
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto;
    gap: var(--s4);
  }
  .layout-head {
    grid-column: auto;
  }
  .stage-frame {
    flex: none;
    min-height: 0;
    aspect-ratio: 16 / 9;
  }
  .side-column {
    position: static;
  }
  .side-column > :deep(.side-panel) {
    position: static;
    max-height: min(55svh, 460px);
  }
}
@media (max-width: 700px) {
  .standalone-head {
    padding: var(--s4) var(--s3) 0;
    margin-bottom: var(--s3);
  }
  .standalone-head .back {
    display: none;
  }
  .state-card,
  .blank,
  .retry-box {
    width: auto;
    margin: var(--s4) var(--s3) 0;
  }
  .player-layout {
    gap: var(--s3);
  }
  .stage-column {
    order: -1;
    border-radius: 0;
    border-inline: 0;
    border-top: 0;
    box-shadow: none;
  }
  .stage-frame {
    border-radius: 0;
  }
  .layout-head {
    padding-inline: var(--s3);
  }
  .layout-head .back {
    display: none;
  }
  .course-heading h1 {
    font-size: var(--text-base);
    color: var(--muted);
    font-weight: 600;
  }
  .standalone-head h1 {
    font-size: var(--text-lg);
    color: var(--ink);
    font-weight: 700;
  }
  .side-column {
    padding-inline: var(--s3);
  }
  .stage-bar {
    padding: var(--s3);
    flex-direction: column;
    gap: var(--s1);
    min-height: 0;
  }
  .stage-placeholder {
    padding: var(--s4);
    gap: var(--s2);
  }
  .stage-frame:has(.stage-error) {
    aspect-ratio: auto;
    min-height: 220px;
  }
  .stage-error svg {
    display: none;
  }
  .stage-badge {
    width: 44px;
    height: 44px;
  }
}
</style>
