<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'

import {
  ApiError,
  getCourseDetail,
  listPublishedVideos,
  publishedVideoPlaybackUrl,
  type PublishedCourseVideo,
} from './api'
import { getChapterPosition, listPublishedChapters, type PublishedChapter } from './chapterApi'
import { listPublishedSubtitles, type PublishedSubtitleSegment } from './studentSubtitleApi'
import {
  buildWebVtt,
  findActiveCaptionText,
  hasShowingCaptionTrack,
  isVideoInFullscreen,
  isVideoInPictureInPicture,
  loadCcEnabled,
  loadLastSelectedVideoId,
  loadPlaybackRate,
  loadSavedPlaybackTime,
  nextPlaybackRate,
  reconcileNativeTrackChange,
  resolveNativeTrackMode,
  saveCcEnabled,
  saveLastSelectedVideoId,
  savePlaybackRate,
  savePlaybackTime,
  syncVideoCaptionTracks,
  type PlaybackRate,
} from './learningHelpers'
import ChapterPanel from './components/ChapterPanel.vue'
import PlayerSidePanel from './components/PlayerSidePanel.vue'
import StudentFeedbackDialog from './components/StudentFeedbackDialog.vue'
import SubtitlePanel from './components/SubtitlePanel.vue'
import SubtitleSearchPanel from './components/SubtitleSearchPanel.vue'
import VideoPlaylist from './components/VideoPlaylist.vue'
import VideoTimelineBar from './components/VideoTimelineBar.vue'
import type { SearchHit } from './subtitleSearchApi'
import {
  computeSeekTarget,
  formatVideoDuration,
  getPlaybackStatusDisplay,
  resolveMediaPlaybackStatus,
  seekToPosition,
  useStudentCoursePlayer,
} from './studentPlayer'
import { formatChapterTime } from './useChapterNavigation'
import {
  STUDENT_FEEDBACK_MAX_LENGTH,
  useStudentFeedback,
} from './useStudentFeedback'
import { formatSubtitleTime } from './useSubtitlePanel'

const props = defineProps<{ courseId: string; userId: string; isCurrentSession: () => boolean }>()
const emit = defineEmits<{ 'session-expired': []; verified: [value: boolean] }>()

const mediaElements = ref<HTMLVideoElement[]>([])
const subtitlePanelRef = ref<InstanceType<typeof SubtitlePanel> | null>(null)
const chapterPanelRef = ref<InstanceType<typeof ChapterPanel> | null>(null)
const searchPanelRef = ref<InstanceType<typeof SubtitleSearchPanel> | null>(null)
function safeStorage(): Storage | null {
  try {
    return globalThis.localStorage ?? null
  } catch {
    return null
  }
}

const stageChapters = shallowRef<PublishedChapter[]>([])
const stageSubtitles = shallowRef<PublishedSubtitleSegment[]>([])
const captionTrackUrl = ref('')
const ccEnabled = ref(loadCcEnabled(safeStorage()))
const nativeCaptionActive = ref(false)
let preferNativeTrack = false
let wasNativeShowing = false
const playbackRate = ref<PlaybackRate>(loadPlaybackRate(safeStorage()))
const searchHits = shallowRef<SearchHit[]>([])
const timelineLocatingChapterId = ref('')
const timelineLocatingSegmentId = ref('')
const stageNotice = ref('')
const jumpHud = ref<{ time: string; label: string } | null>(null)
let jumpHudTimer: ReturnType<typeof setTimeout> | undefined
let stageChapterAbort: AbortController | undefined
let stageSubtitleAbort: AbortController | undefined
let stageJumpAbort: AbortController | undefined
let stageSubtitleVersion = 0
let stageChapterVersion = 0
let navigationEpoch = 0
let lastSavedAtMs = 0
type NavigationSource = 'timeline' | 'search' | 'chapter' | 'subtitle'
const restoredForVideo = new Set<string>()
const staging = ref<{ id: string; signal: AbortSignal }>()
const stageColumn = ref<HTMLElement | null>(null)
const sideColumn = ref<HTMLElement | null>(null)
const stoppedVideos = new WeakSet<HTMLVideoElement>()
const panel = ref<'playlist' | 'subtitles' | 'chapters' | 'search'>('playlist')
const searching = computed(() => panel.value === 'search')
const fromPosition = ref(false)
const initialPausedSelect = ref(false)
const currentTime = ref<number | null>(null)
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
  syncSelectedDuration,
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

const nextVideo = computed<PublishedCourseVideo | null>(() => {
  if (selectedIndex.value < 0) return null
  return videos.value[selectedIndex.value + 1] ?? null
})

const activeCaptionText = computed(() => findActiveCaptionText(stageSubtitles.value, currentTime.value))

function revokeCaptionTrack(): void {
  if (captionTrackUrl.value) {
    URL.revokeObjectURL(captionTrackUrl.value)
    captionTrackUrl.value = ''
  }
}

function applyStageSubtitles(items: PublishedSubtitleSegment[]): void {
  stageSubtitles.value = items
  revokeCaptionTrack()
  if (items.length && typeof URL.createObjectURL === 'function') {
    const vtt = buildWebVtt(items)
    captionTrackUrl.value = URL.createObjectURL(new Blob([vtt], { type: 'text/vtt' }))
  }
}

function syncActiveCaptionTracks(): void {
  const active = player.value
  const doc = typeof document === 'undefined' ? null : document
  const isFullscreen = isVideoInFullscreen(active, doc)
  const isPictureInPicture = isVideoInPictureInPicture(active, doc)
  const mode = resolveNativeTrackMode({
    ccEnabled: ccEnabled.value,
    isFullscreen,
    isPictureInPicture,
    preferNativeTrack,
  })
  wasNativeShowing = Boolean(active) && mode === 'showing'
  nativeCaptionActive.value = isFullscreen || isPictureInPicture || (Boolean(active) && mode === 'showing')
  syncVideoCaptionTracks(active, mode)
  for (const el of mediaElements.value) {
    if (el !== active) syncVideoCaptionTracks(el, 'hidden')
  }
}

function handleNativeTextTrackChange(): void {
  const active = player.value
  if (!active) return
  const doc = typeof document === 'undefined' ? null : document
  const next = reconcileNativeTrackChange({
    ccEnabled: ccEnabled.value,
    isFullscreen: isVideoInFullscreen(active, doc),
    isPictureInPicture: isVideoInPictureInPicture(active, doc),
    preferNativeTrack,
    wasNativeShowing,
    nowShowing: hasShowingCaptionTrack(active),
  })
  preferNativeTrack = next.preferNativeTrack
  wasNativeShowing = next.wasNativeShowing
  nativeCaptionActive.value = next.nativeCaptionActive
  if (next.ccEnabled !== ccEnabled.value) {
    ccEnabled.value = next.ccEnabled
    saveCcEnabled(safeStorage(), next.ccEnabled)
  }
}

function handlePanelSubtitlesChange(videoId: string, items: PublishedSubtitleSegment[]): void {
  if (selectedVideoId.value !== videoId || !props.isCurrentSession()) return
  stageSubtitleVersion += 1
  stageSubtitleAbort?.abort()
  stageSubtitleAbort = undefined
  applyStageSubtitles(items)
}

function handlePanelChaptersChange(videoId: string, items: PublishedChapter[]): void {
  if (selectedVideoId.value !== videoId || !props.isCurrentSession()) return
  stageChapterVersion += 1
  stageChapterAbort?.abort()
  stageChapterAbort = undefined
  stageChapters.value = items
}

function cancelPendingNavigation(except?: NavigationSource): void {
  navigationEpoch += 1
  stageJumpAbort?.abort()
  stageJumpAbort = undefined
  if (except !== 'search') searchPanelRef.value?.cancelLocate()
  if (except !== 'chapter') chapterPanelRef.value?.cancelLocate()
  if (except !== 'subtitle') subtitlePanelRef.value?.cancelLocate()
  staging.value = undefined
  timelineLocatingChapterId.value = ''
  timelineLocatingSegmentId.value = ''
}

function handlePanelLocateStart(source: 'search' | 'chapter' | 'subtitle'): void {
  cancelPendingNavigation(source)
  stageNotice.value = ''
}

function clearStageSubtitles(): void {
  stageSubtitleVersion += 1
  stageSubtitleAbort?.abort()
  stageSubtitleAbort = undefined
  stageSubtitles.value = []
  revokeCaptionTrack()
}

async function loadStageSubtitles(videoId: string | null): Promise<void> {
  clearStageSubtitles()
  if (!videoId || view.value.kind !== 'course') return
  const courseId = view.value.course.id
  const controller = new AbortController()
  const version = stageSubtitleVersion
  stageSubtitleAbort = controller
  try {
    const items = await listPublishedSubtitles(courseId, videoId, controller.signal)
    if (
      controller.signal.aborted ||
      version !== stageSubtitleVersion ||
      !props.isCurrentSession() ||
      selectedVideoId.value !== videoId
    ) return
    applyStageSubtitles(items)
  } catch (failure) {
    if (controller.signal.aborted || version !== stageSubtitleVersion) return
    if (failure instanceof ApiError && (failure.status === 401 || failure.status === 403)) {
      handleDenied(failure.status)
      return
    }
    stageSubtitles.value = []
  } finally {
    if (stageSubtitleAbort === controller) stageSubtitleAbort = undefined
  }
}

function toggleCc(): void {
  preferNativeTrack = false
  ccEnabled.value = !ccEnabled.value
  saveCcEnabled(safeStorage(), ccEnabled.value)
  syncActiveCaptionTracks()
}

function cyclePlaybackRate(): void {
  playbackRate.value = nextPlaybackRate(playbackRate.value)
  savePlaybackRate(safeStorage(), playbackRate.value)
  if (player.value) player.value.playbackRate = playbackRate.value
  showJumpHud(currentTime.value ?? 0, `已切换至 ${playbackRate.value}× 倍速`)
}

function clearSearchHits(): void {
  searchHits.value = []
  searchPanelRef.value?.clear()
}

function playNextVideo(): void {
  if (!nextVideo.value) return
  cancelPendingNavigation()
  stageNotice.value = ''
  fromPosition.value = false
  initialPausedSelect.value = false
  stopCurrentPlayback()
  selectVideo(nextVideo.value.id)
}

function isActiveVideoElement(videoEl: HTMLVideoElement): boolean {
  return videoEl === player.value && !stoppedVideos.has(videoEl)
}

function getActiveVideo(event: Event): HTMLVideoElement | null {
  const target = event.currentTarget
  if (!(target instanceof HTMLVideoElement)) return null
  return isActiveVideoElement(target) ? target : null
}

function stopCurrentPlayback(): void {
  currentTime.value = null
  const videoEl = player.value
  if (!videoEl) return
  stoppedVideos.add(videoEl)
  videoEl.pause()
  videoEl.removeAttribute('src')
  videoEl.load()
}

const {
  activeTarget: feedbackTarget,
  content: feedbackContent,
  submitting: feedbackSubmitting,
  error: feedbackError,
  notice: feedbackNotice,
  trimmedLength: feedbackLength,
  isTargetPending: isFeedbackPending,
  open: openFeedback,
  close: closeFeedback,
  dismissNotice: dismissFeedbackNotice,
  reset: resetFeedback,
  submit: submitFeedback,
} = useStudentFeedback({
  courseId: () => props.courseId,
  isCurrentSession: props.isCurrentSession,
  onDenied: status => handleDenied(status),
  onUnavailable: videoId => handleContentUnavailable(videoId),
  onTargetNotFound: target => {
    if (target.targetType === 'subtitle_segment' && panel.value === 'subtitles') {
      void subtitlePanelRef.value?.reload()
    } else if (target.targetType === 'chapter' && panel.value === 'chapters') {
      void chapterPanelRef.value?.reload()
    }
  },
})

function openSubtitleFeedback(segment: {
  segment_id: string
  video_id: string
  video_title: string
  text: string
  start_seconds: number
}) {
  openFeedback({
    targetType: 'subtitle_segment',
    targetId: segment.segment_id,
    videoId: segment.video_id,
    title: `${segment.video_title} · ${formatSubtitleTime(segment.start_seconds)}`,
    excerpt: segment.text,
  })
}

function openChapterFeedback(chapter: {
  chapter_id: string
  title: string
  start_seconds: number
}) {
  if (!selectedVideo.value) return
  openFeedback({
    targetType: 'chapter',
    targetId: chapter.chapter_id,
    videoId: selectedVideo.value.id,
    title: `${selectedVideo.value.title} · ${formatChapterTime(chapter.start_seconds)}`,
    excerpt: chapter.title,
  })
}

function clearJumpHud(): void {
  if (jumpHudTimer) {
    clearTimeout(jumpHudTimer)
    jumpHudTimer = undefined
  }
  jumpHud.value = null
}

function showJumpHud(seconds: number, label: string): void {
  clearJumpHud()
  jumpHud.value = { time: formatSubtitleTime(seconds), label }
  jumpHudTimer = setTimeout(() => {
    jumpHud.value = null
    jumpHudTimer = undefined
  }, 1800)
}

function clearStageChapters(): void {
  stageChapterVersion += 1
  stageChapterAbort?.abort()
  stageChapterAbort = undefined
  stageChapters.value = []
}

async function loadStageChapters(videoId: string | null): Promise<void> {
  clearStageChapters()
  if (!videoId || view.value.kind !== 'course') return
  const courseId = view.value.course.id
  const controller = new AbortController()
  const version = stageChapterVersion
  stageChapterAbort = controller
  try {
    const items = await listPublishedChapters(courseId, videoId, controller.signal)
    if (
      controller.signal.aborted ||
      version !== stageChapterVersion ||
      !props.isCurrentSession() ||
      selectedVideoId.value !== videoId
    ) return
    stageChapters.value = items
  } catch (failure) {
    if (controller.signal.aborted || version !== stageChapterVersion) return
    if (failure instanceof ApiError && (failure.status === 401 || failure.status === 403)) {
      handleDenied(failure.status)
      return
    }
    stageChapters.value = []
  } finally {
    if (stageChapterAbort === controller) stageChapterAbort = undefined
  }
}

async function handleTimelineChapterSelect(chapterId: string): Promise<void> {
  const video = selectedVideo.value
  const chapter = stageChapters.value.find(item => item.chapter_id === chapterId)
  if (!video || !chapter || view.value.kind !== 'course') return
  cancelPendingNavigation()
  stageNotice.value = ''
  const controller = new AbortController()
  stageJumpAbort = controller
  const epoch = navigationEpoch
  timelineLocatingChapterId.value = chapterId
  try {
    const seconds = await getChapterPosition(view.value.course.id, video.id, chapterId, controller.signal)
    if (controller.signal.aborted || epoch !== navigationEpoch || !props.isCurrentSession()) return
    await openPosition(video.id, seconds, controller.signal)
    if (controller.signal.aborted || epoch !== navigationEpoch) return
    showJumpHud(seconds, chapter.title)
    if (seconds !== chapter.start_seconds) {
      void loadStageChapters(video.id)
    }
  } catch (failure) {
    if (controller.signal.aborted || epoch !== navigationEpoch) return
    clearJumpHud()
    if (failure instanceof ApiError && (failure.status === 401 || failure.status === 403)) {
      handleDenied(failure.status)
    } else if (failure instanceof ApiError && failure.status === 404) {
      if (failure.code === 'TARGET_NOT_FOUND') {
        void loadStageChapters(video.id)
        stageNotice.value = '该章节已变更或不可用，已刷新目录'
      } else {
        handleChapterUnavailable(video.id)
        stageNotice.value = '该视频已暂时停止发布，已刷新课程视频列表'
      }
    } else if (failure instanceof ApiError && failure.status === 409) {
      stageNotice.value = '时间点无效，无法跳转'
    } else if (failure instanceof ApiError && failure.status === 422) {
      stageNotice.value = '定位参数有误，请刷新'
    } else {
      stageNotice.value = '定位失败，请稍后重试'
    }
  } finally {
    if (stageJumpAbort === controller) {
      stageJumpAbort = undefined
      timelineLocatingChapterId.value = ''
    }
  }
}

async function handleTimelineHitSelect(hit: SearchHit): Promise<void> {
  if (!searchPanelRef.value) return
  const locatePromise = searchPanelRef.value.locate(hit)
  const epoch = navigationEpoch
  timelineLocatingSegmentId.value = hit.segment_id
  try {
    const outcome = await locatePromise
    if (epoch !== navigationEpoch) return
    if (outcome.ok) {
      showJumpHud(hit.start_seconds, hit.text)
    } else if (!outcome.cancelled) {
      clearJumpHud()
      stageNotice.value = outcome.message || '定位失败，请稍后重试'
    }
  } finally {
    if (timelineLocatingSegmentId.value === hit.segment_id) timelineLocatingSegmentId.value = ''
  }
}

function reloadCourse(): void {
  mediaCheck?.abort()
  cancelPendingNavigation()
  clearStageChapters()
  clearStageSubtitles()
  clearJumpHud()
  stageNotice.value = ''
  searchHits.value = []
  restoredForVideo.clear()
  resetFeedback(true)
  panel.value = 'playlist'
  fromPosition.value = false
  initialPausedSelect.value = false
  stopCurrentPlayback()
  void loadCourse(props.courseId)
}

function handleDenied(status: 401 | 403) {
  mediaCheck?.abort()
  cancelPendingNavigation()
  clearStageChapters()
  clearStageSubtitles()
  clearJumpHud()
  stageNotice.value = ''
  searchHits.value = []
  restoredForVideo.clear()
  resetFeedback(true)
  stopCurrentPlayback()
  panel.value = 'playlist'
  denyAccess()
  if (status === 401) emit('session-expired')
}

function hasVideo(id: string) {
  return videos.value.some(video => video.id === id)
}

// Rechecking access belongs to the course, even after the initiating panel closes.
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
    cancelPendingNavigation()
    clearJumpHud()
    clearStageChapters()
    clearStageSubtitles()
    stopCurrentPlayback()
    stageNotice.value = '该视频已暂时停止发布，已刷新课程视频列表'
    if (panel.value === 'chapters' || panel.value === 'subtitles') panel.value = 'playlist'
  }
  if (feedbackTarget.value && !published?.some(video => video.id === feedbackTarget.value!.videoId) && !feedbackSubmitting.value) {
    closeFeedback()
  }
  updatePublished(published)
}

// 视频撤回会卸载章节或字幕面板。由课程页等待服务端确认合集，失败时保留重试入口。
function handleChapterUnavailable(videoId: string) {
  if (videoId !== selectedVideoId.value) return
  applyPlaylist(null)
  void recheckVideos()
}

function handleContentUnavailable(videoId: string) {
  if (videoId === selectedVideoId.value) {
    applyPlaylist(null)
    void recheckVideos()
  } else {
    void refreshVideos(videoId).catch(() => {})
  }
}

async function recheckVideos() {
  try {
    await refreshVideos()
  } catch {
    // 合集未确认时显示课程页的刷新错误，媒体加载失败时保留播放器的重试操作。
  }
}

// Both panels unmount on switch and cancel their own pending jump.
async function openPosition(videoId: string, seconds: number, signal: AbortSignal) {
  signal.throwIfAborted()
  if (!hasVideo(videoId)) throw new ApiError(404)
  const epoch = navigationEpoch
  const assertStillCurrent = () => {
    if (epoch !== navigationEpoch) throw new DOMException('Aborted', 'AbortError')
  }
  // 合集时长可能已过期。字幕和章节都按最新定位响应与实际媒体时长校验。
  staging.value = { id: videoId, signal }
  try {
    await nextTick()
    signal.throwIfAborted()
    assertStillCurrent()
    const media = mediaElements.value.find(el => el.dataset.videoId === videoId)
    if (!media) throw new ApiError(503)
    await seekToPosition(media, seconds, signal, () => {
      assertStillCurrent()
      if (!props.isCurrentSession()) throw new ApiError(401)
      if (!hasVideo(videoId) || stoppedVideos.has(media)) throw new ApiError(404)
    })
    signal.throwIfAborted()
    assertStillCurrent()
    fromPosition.value = true
    initialPausedSelect.value = false
    stageNotice.value = ''
    if (media !== player.value) {
      stopCurrentPlayback()
      selectVideo(videoId)
    }
    syncSelectedDuration(media.duration)
    currentTime.value = media.currentTime
    media.playbackRate = playbackRate.value
    void Promise.resolve(media.play()).then(() => {
      if (isActiveVideoElement(media) && !media.paused) setPlaybackStatus(resolveMediaPlaybackStatus(media))
    }).catch(() => {
      if (isActiveVideoElement(media) && media.paused) setPlaybackStatus('paused')
    })
    setPlaybackStatus('paused')
    const matchedChapter = videoId === selectedVideoId.value
      ? [...stageChapters.value].reverse().find(ch => ch.start_seconds <= seconds && seconds < ch.end_seconds)
      : undefined
    showJumpHud(seconds, matchedChapter ? matchedChapter.title : '已定位讲解片段')
  } finally {
    if (staging.value?.signal === signal) staging.value = undefined
  }
}

function handleSelectVideo(video: PublishedCourseVideo): void {
  cancelPendingNavigation()
  stageNotice.value = ''
  clearJumpHud()
  if (selectedVideoId.value === video.id && !playbackFailed.value) return
  fromPosition.value = false
  initialPausedSelect.value = false
  stopCurrentPlayback()
  selectVideo(video.id)
}

function retrySelectedVideo(): void {
  if (!selectedVideo.value) return
  cancelPendingNavigation()
  stageNotice.value = ''
  clearJumpHud()
  fromPosition.value = false
  initialPausedSelect.value = false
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
  currentTime.value = videoEl.currentTime
  if (selectedVideoId.value && view.value.kind === 'course') {
    savePlaybackTime(safeStorage(), props.userId, view.value.course.id, selectedVideoId.value, videoEl.currentTime, videoEl.duration)
  }
  setPlaybackStatus(videoEl.ended ? 'ended' : 'paused')
}

function handlePlaybackEnded(event: Event): void {
  const videoEl = getActiveVideo(event)
  if (!videoEl) return
  currentTime.value = videoEl.currentTime
  if (selectedVideoId.value && view.value.kind === 'course') {
    savePlaybackTime(safeStorage(), props.userId, view.value.course.id, selectedVideoId.value, videoEl.duration || videoEl.currentTime, videoEl.duration)
  }
  setPlaybackStatus('ended')
}

function handlePlaybackSeeked(event: Event): void {
  const videoEl = getActiveVideo(event)
  if (!videoEl) return
  currentTime.value = videoEl.currentTime
  syncPlaybackStateFromElement(videoEl)
}

function handleTimeUpdate(event: Event): void {
  const videoEl = getActiveVideo(event)
  if (!videoEl) return
  currentTime.value = videoEl.currentTime
  const now = Date.now()
  if (now - lastSavedAtMs >= 2000 && selectedVideoId.value && view.value.kind === 'course') {
    lastSavedAtMs = now
    savePlaybackTime(safeStorage(), props.userId, view.value.course.id, selectedVideoId.value, videoEl.currentTime, videoEl.duration)
  }
}

function handlePlaybackReady(event: Event): void {
  const videoEl = getActiveVideo(event)
  if (!videoEl) return
  videoEl.playbackRate = playbackRate.value
  syncActiveCaptionTracks()
  if (playbackStatus.value !== 'loading') return
  syncSelectedDuration(videoEl.duration)
  if (
    !fromPosition.value &&
    selectedVideoId.value &&
    view.value.kind === 'course' &&
    !restoredForVideo.has(selectedVideoId.value)
  ) {
    restoredForVideo.add(selectedVideoId.value)
    const saved = loadSavedPlaybackTime(safeStorage(), props.userId, view.value.course.id, selectedVideoId.value, videoEl.duration)
    if (saved !== null) {
      videoEl.currentTime = saved
      currentTime.value = saved
      showJumpHud(saved, '已恢复上次观看进度')
    }
  }
  currentTime.value = videoEl.currentTime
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
  if (fromPosition.value || initialPausedSelect.value || staging.value?.id === selectedVideoId.value) {
    initialPausedSelect.value = false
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

function handlePlaybackError(event: Event) {
  const video = getActiveVideo(event)
  if (video) {
    stopCurrentPlayback()
    markPlaybackFailed()
  } else if (event.currentTarget instanceof HTMLVideoElement &&
             event.currentTarget.dataset.videoId !== staging.value?.id) {
    return
  }
  // A native media error does not tell us whether access was revoked.
  void recheckVideos()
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
  if (feedbackTarget.value !== null) return
  const targetEl = event.target instanceof HTMLElement ? event.target : null
  const inEditable = Boolean(targetEl && (
    targetEl.tagName === 'INPUT' ||
    targetEl.tagName === 'TEXTAREA' ||
    targetEl.tagName === 'SELECT' ||
    targetEl.isContentEditable
  ))
  if (
    event.key === '/' &&
    !event.defaultPrevented &&
    !event.altKey &&
    !event.ctrlKey &&
    !event.metaKey &&
    !inEditable &&
    view.value.kind === 'course' &&
    Boolean(view.value.videos?.length)
  ) {
    event.preventDefault()
    panel.value = 'search'
    void nextTick(() => searchPanelRef.value?.focusSearch())
    return
  }
  if (
    event.code === 'Space' &&
    !event.repeat &&
    !event.defaultPrevented &&
    !event.altKey &&
    !event.ctrlKey &&
    !event.metaKey &&
    !event.shiftKey &&
    !targetEl?.closest('input,textarea,button,a,select,video,summary,[contenteditable],[role="button"]') &&
    player.value &&
    !playbackFailed.value
  ) {
    event.preventDefault()
    if (player.value.paused) void Promise.resolve(player.value.play()).catch(() => {})
    else player.value.pause()
    return
  }
  if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  if (!isSeekShortcutTarget(event.target)) return
  const direction = event.key === 'ArrowRight' ? 1 : -1
  if (seekByDirection(direction)) {
    event.preventDefault()
  }
}

watch(selectedVideoId, videoId => {
  preferNativeTrack = false
  wasNativeShowing = false
  void loadStageChapters(videoId)
  void loadStageSubtitles(videoId)
  if (videoId && view.value.kind === 'course') {
    saveLastSelectedVideoId(safeStorage(), props.userId, view.value.course.id, videoId)
  }
})

watch(player, (next, _prev, onCleanup) => {
  const tracks = next?.textTracks
  if (tracks && typeof tracks.addEventListener === 'function') {
    tracks.addEventListener('change', handleNativeTextTrackChange)
    onCleanup(() => tracks.removeEventListener('change', handleNativeTextTrackChange))
  }
}, { immediate: true })

watch(panel, (next) => {
  if (next === 'search') {
    void nextTick(() => searchPanelRef.value?.focusSearch())
  }
})

watch(() => (view.value.kind === 'course' ? view.value.videos : null), (list) => {
  if (!list?.length || selectedVideoId.value !== null || view.value.kind !== 'course') return
  const lastId = loadLastSelectedVideoId(safeStorage(), props.userId, view.value.course.id)
  const target = (lastId && list.find(item => item.id === lastId)) || list[0]
  if (target) {
    fromPosition.value = false
    initialPausedSelect.value = true
    selectVideo(target.id)
  }
})

watch([player, ccEnabled, captionTrackUrl], () => {
  void nextTick(syncActiveCaptionTracks)
}, { immediate: true })

watch(() => [props.courseId, props.userId], () => {
  reloadCourse()
})

onMounted(() => {
  reloadCourse()
  window.addEventListener('keydown', handleSeekKeydown)
  document.addEventListener('fullscreenchange', syncActiveCaptionTracks)
  document.addEventListener('webkitfullscreenchange', syncActiveCaptionTracks)
})
onBeforeUnmount(() => {
  mediaCheck?.abort()
  cancelPendingNavigation()
  clearStageChapters()
  clearStageSubtitles()
  clearJumpHud()
  resetFeedback(true)
  window.removeEventListener('keydown', handleSeekKeydown)
  document.removeEventListener('fullscreenchange', syncActiveCaptionTracks)
  document.removeEventListener('webkitfullscreenchange', syncActiveCaptionTracks)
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

    <div v-if="view.kind === 'loading'" class="loading-shell" role="status" aria-label="正在加载课程">
      <div class="skeleton sk-stage"></div>
      <div class="skeleton sk-side"></div>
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
          </div>
        </header>

        <section ref="stageColumn" class="stage-column" :aria-labelledby="selectedVideo ? 'student-video-title' : 'stage-empty-title'">
          <div class="stage-frame">
            <transition name="hud">
              <div v-if="jumpHud" class="jump-hud" role="status" aria-live="polite">
                <span class="hud-time tabular">{{ jumpHud.time }}</span>
                <span class="hud-label">{{ jumpHud.label }}</span>
              </div>
            </transition>
            <div v-if="ccEnabled && activeCaptionText && !nativeCaptionActive && !playbackFailed && selectedVideo" class="cc-overlay" aria-hidden="true">
              <span>{{ activeCaptionText }}</span>
            </div>
            <div v-if="playbackStatus === 'ended' && nextVideo && !playbackFailed" class="next-banner" role="status">
              <div class="next-banner-copy">
                <span class="next-tag">本节已播完</span>
                <strong class="next-title">下一节：{{ nextVideo.title }}</strong>
              </div>
              <button type="button" class="primary next-play-btn" @click="playNextVideo">播放下一节</button>
            </div>
            <video
              v-for="id in mediaIds"
              v-show="selectedVideoId === id && !playbackFailed"
              :key="id"
              ref="mediaElements"
              :data-video-id="id"
              class="video-player"
              :src="publishedVideoPlaybackUrl(view.course.id, id)"
              controls
              :autoplay="id === selectedVideoId && !playbackFailed && !fromPosition && !initialPausedSelect"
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
              @timeupdate="handleTimeUpdate"
              @seeked="handlePlaybackSeeked"
              @error="handlePlaybackError"
              @enterpictureinpicture="syncActiveCaptionTracks"
              @leavepictureinpicture="syncActiveCaptionTracks"
              @webkitbeginfullscreen="syncActiveCaptionTracks"
              @webkitendfullscreen="syncActiveCaptionTracks"
            >
              <track
                v-if="id === selectedVideoId && captionTrackUrl"
                :key="captionTrackUrl"
                kind="subtitles"
                srclang="zh"
                label="课程字幕"
                :src="captionTrackUrl"
                @load="syncActiveCaptionTracks"
              >
            </video>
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

          <VideoTimelineBar
            v-if="selectedVideo && !playbackFailed"
            :chapters="stageChapters"
            :hits="searchHits"
            :active-video-id="selectedVideoId"
            :duration-seconds="selectedVideo.durationSeconds"
            :current-time="currentTime"
            :locating-chapter-id="timelineLocatingChapterId"
            :locating-segment-id="timelineLocatingSegmentId"
            :has-subtitles="stageSubtitles.length > 0"
            :cc-enabled="ccEnabled"
            :playback-rate="playbackRate"
            @select-chapter="handleTimelineChapterSelect"
            @select-hit="handleTimelineHitSelect"
            @toggle-cc="toggleCc"
            @cycle-rate="cyclePlaybackRate"
            @clear-hits="clearSearchHits"
          />

          <div v-if="stageNotice" class="stage-notice" role="alert">
            <span>{{ stageNotice }}</span>
            <button type="button" class="link" @click="stageNotice = ''">关闭</button>
          </div>

          <footer class="stage-bar">
            <template v-if="selectedVideo">
              <div class="now-playing">
                <span class="status-pill" :data-status="playbackStatus">
                  <span class="status-dot" aria-hidden="true"></span>
                  {{ stageStatusDisplay.stageLabel }}
                </span>
                <h2 id="student-video-title" class="video-title">{{ selectedVideo.title }}</h2>
              </div>
              <span v-if="selectedDuration !== null" class="video-duration tabular">{{ selectedDuration }}</span>
            </template>
            <p v-else-if="searching" class="hint">可搜索本课 {{ view.videos.length }} 条已发布视频的字幕。</p>
            <p v-else class="hint">尚未选择视频，请从课程合集中选择任意一条开始观看。</p>
          </footer>
        </section>

        <div ref="sideColumn" class="side-column">
          <div class="side-card">
            <nav class="panel-nav" aria-label="课程视频导航">
              <button type="button" :aria-pressed="panel === 'playlist'" @click="panel = 'playlist'">
                <svg viewBox="0 0 20 20" aria-hidden="true">
                  <rect x="2" y="3" width="16" height="12" rx="2" />
                  <path d="M7 18h6" /><path d="m8 6 5 3-5 3z" fill="currentColor" stroke="none" />
                </svg>课程合集
              </button>
              <button type="button" :aria-pressed="panel === 'subtitles'" @click="panel = 'subtitles'">
                <svg viewBox="0 0 20 20" aria-hidden="true">
                  <rect x="2" y="4" width="16" height="12" rx="2" />
                  <path d="M5 10h6M5 13h10M13 10h2" />
                </svg>视频字幕
              </button>
              <button type="button" :aria-pressed="panel === 'chapters'" @click="panel = 'chapters'">
                <svg viewBox="0 0 20 20" aria-hidden="true">
                  <path d="M7 4h11M7 10h11M7 16h11M2 4h1M2 10h1M2 16h1" />
                </svg>章节目录
              </button>
              <button type="button" :aria-pressed="searching" @click="panel = 'search'">
                <svg viewBox="0 0 20 20" aria-hidden="true">
                  <circle cx="8" cy="8" r="6" /><path d="m13 13 5 5" />
                </svg>字幕搜索
              </button>
            </nav>
            <div
              v-if="feedbackNotice"
              class="feedback-notice"
              :data-tone="feedbackNotice.tone"
              :role="feedbackNotice.tone === 'warning' ? 'alert' : 'status'"
            >
              <span>{{ feedbackNotice.message }}</span>
              <button type="button" class="link" @click="dismissFeedbackNotice">关闭</button>
            </div>
            <SubtitleSearchPanel
              v-show="searching"
              ref="searchPanelRef"
              :key="view.course.id"
              :course-id="view.course.id"
              :is-current-session="isCurrentSession"
              :has-video="hasVideo"
              :refresh-videos="refreshVideos"
              :open-position="openPosition"
              :on-locate-start="() => handlePanelLocateStart('search')"
              @denied="handleDenied"
              @hits-change="searchHits = $event"
            >
              <template #feedback="{ segment }">
                <button
                  type="button"
                  class="link feedback-trigger"
                  @click="openSubtitleFeedback(segment)"
                >
                  {{ isFeedbackPending('subtitle_segment', segment.segment_id) ? '再次反馈' : '反馈错误' }}
                </button>
              </template>
            </SubtitleSearchPanel>
            <SubtitlePanel
              v-if="!searching && panel === 'subtitles' && selectedVideo"
              ref="subtitlePanelRef"
              :course-id="view.course.id"
              :video="selectedVideo"
              :current-time="currentTime"
              :is-current-session="isCurrentSession"
              :open-position="openPosition"
              :on-locate-start="() => handlePanelLocateStart('subtitle')"
              @unavailable="handleChapterUnavailable"
              @denied="handleDenied"
              @subtitles-change="handlePanelSubtitlesChange(selectedVideo.id, $event)"
            >
              <template #feedback="{ segment }">
                <button
                  type="button"
                  class="link feedback-trigger"
                  @click="openSubtitleFeedback({
                    segment_id: segment.segment_id,
                    video_id: selectedVideo.id,
                    video_title: selectedVideo.title,
                    text: segment.text,
                    start_seconds: segment.start_seconds,
                  })"
                >
                  {{ isFeedbackPending('subtitle_segment', segment.segment_id) ? '再次反馈' : '反馈错误' }}
                </button>
              </template>
            </SubtitlePanel>
            <PlayerSidePanel v-else-if="!searching && panel === 'subtitles'" title="视频字幕">
              <div class="select-prompt">
                <p>选择视频后即可查看这段视频的字幕。</p>
                <button class="secondary" type="button" @click="panel = 'playlist'">选择视频</button>
              </div>
            </PlayerSidePanel>
            <ChapterPanel
              v-else-if="!searching && panel === 'chapters' && selectedVideo"
              ref="chapterPanelRef"
              :course-id="view.course.id"
              :video="selectedVideo"
              :current-time="currentTime"
              :is-current-session="isCurrentSession"
              :open-position="openPosition"
              :on-locate-start="() => handlePanelLocateStart('chapter')"
              @unavailable="handleChapterUnavailable"
              @denied="handleDenied"
              @chapters-change="handlePanelChaptersChange(selectedVideo.id, $event)"
            >
              <template #feedback="{ chapter }">
                <button
                  type="button"
                  class="link feedback-trigger"
                  @click="openChapterFeedback(chapter)"
                >
                  {{ isFeedbackPending('chapter', chapter.chapter_id) ? '再次反馈' : '反馈错误' }}
                </button>
              </template>
            </ChapterPanel>
            <PlayerSidePanel v-else-if="!searching && panel === 'chapters'" title="章节目录">
              <div class="select-prompt">
                <p>选择视频后即可查看这段视频的章节。</p>
                <button class="secondary" type="button" @click="panel = 'playlist'">选择视频</button>
              </div>
            </PlayerSidePanel>
            <PlayerSidePanel v-else-if="!searching" title="课程合集">
              <template #toolbar>
                <p class="playlist-meta">{{ selectedVideo ? '当前播放' : '已发布视频' }}<span>{{ playlistMeta }}</span></p>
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
      </div>
    </template>

    <StudentFeedbackDialog
      :target="feedbackTarget"
      :content="feedbackContent"
      :trimmed-length="feedbackLength"
      :max-length="STUDENT_FEEDBACK_MAX_LENGTH"
      :submitting="feedbackSubmitting"
      :error="feedbackError"
      @update:content="feedbackContent = $event"
      @submit="submitFeedback"
      @close="closeFeedback"
    />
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
.loading-shell {
  display: grid;
  grid-template-columns: minmax(0, 1fr) clamp(320px, 26vw, 440px);
  gap: var(--s5);
  min-height: min(62svh, 520px);
}
.sk-stage, .sk-side {
  border-radius: var(--radius-lg);
}
.state-card,
.blank {
  max-width: 760px;
  width: 100%;
  margin: var(--s6) auto 0;
  background: var(--paper);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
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
  grid-template-columns: minmax(0, 1fr) clamp(340px, 27vw, 450px);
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
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
  overflow: hidden;
}
.stage-frame {
  position: relative;
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  min-height: clamp(260px, 44svh, 360px);
  width: 100%;
  background: var(--stage-bg);
  overflow: hidden;
}
.jump-hud {
  position: absolute;
  top: 14px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 6;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  max-width: min(86%, 400px);
  padding: 6px 13px;
  border-radius: var(--pill);
  background: rgba(11, 15, 25, 0.86);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  border: 1px solid rgba(255, 255, 255, 0.16);
  box-shadow: 0 8px 20px rgba(0, 0, 0, 0.38);
  color: #f9fafb;
  font-size: var(--text-xs);
  pointer-events: none;
}
.hud-time {
  flex: none;
  font-family: var(--mono);
  font-weight: 700;
  color: #fbbf24;
}
.hud-label {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  font-weight: 500;
}
.hud-enter-active, .hud-leave-active {
  transition: opacity 180ms var(--ease-out), transform 180ms var(--ease-out);
}
.hud-enter-from, .hud-leave-to {
  opacity: 0;
  transform: translate(-50%, -6px);
}
.cc-overlay {
  position: absolute;
  bottom: 52px;
  left: 50%;
  transform: translateX(-50%);
  max-width: min(88%, 680px);
  z-index: 4;
  pointer-events: none;
  text-align: center;
}
.cc-overlay span {
  display: inline-block;
  padding: 4px 12px;
  border-radius: 6px;
  background: rgba(11, 15, 25, 0.78);
  color: #f9fafb;
  font-size: clamp(0.84rem, 1.3vw, 1rem);
  line-height: 1.45;
  white-space: pre-line;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.45);
}
.next-banner {
  position: absolute;
  bottom: 58px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 7;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 16px;
  width: min(90%, 480px);
  padding: 10px 14px;
  border-radius: var(--radius-lg);
  background: rgba(17, 24, 39, 0.92);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  border: 1px solid rgba(255, 255, 255, 0.16);
  box-shadow: 0 12px 28px rgba(0, 0, 0, 0.42);
  color: #f9fafb;
}
.next-banner-copy {
  display: grid;
  gap: 2px;
  min-width: 0;
  flex: 1 1 180px;
}
.next-tag {
  font-size: 0.7rem;
  color: #93c5fd;
  font-weight: 600;
}
.next-title {
  font-size: var(--text-sm);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.next-play-btn {
  min-height: 32px;
  padding-inline: 12px;
  font-size: var(--text-xs);
}
.stage-notice {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--s3);
  padding: 8px var(--s4);
  background: var(--warning-soft);
  color: var(--warning);
  font-size: var(--text-xs);
  font-weight: 500;
  border-top: 1px solid rgba(217, 119, 6, 0.2);
}
.stage-notice .link {
  color: inherit;
  font-size: var(--text-xs);
  white-space: nowrap;
}
.video-player {
  position: absolute;
  inset: 0;
  display: block;
  width: 100%;
  height: 100%;
  object-fit: contain;
  background: var(--stage-bg);
}
.video-player:focus-visible {
  box-shadow: inset 0 0 0 3px var(--accent);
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
  background: var(--stage-bg);
  color: #f9fafb;
}
.stage-placeholder h2,
.stage-placeholder h3 {
  font-size: var(--text-lg);
  color: #f9fafb;
}
.stage-placeholder p {
  max-width: 44ch;
  color: rgba(255, 255, 255, 0.64);
  font-size: var(--text-sm);
}
.stage-badge {
  width: 58px;
  height: 58px;
  border-radius: var(--pill);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: rgba(255, 255, 255, 0.08);
  color: #93c5fd;
  border: 1px solid rgba(255, 255, 255, 0.14);
}
.stage-error {
  background: var(--error-soft);
  color: var(--error);
}
.stage-error h3 { color: var(--error); }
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
  align-items: center;
  justify-content: space-between;
  gap: var(--s4);
  padding: 13px 18px;
  border-top: 1px solid var(--rule);
  min-height: 58px;
  background: var(--paper);
}
.now-playing {
  flex: 1 1 auto;
  display: flex;
  align-items: center;
  gap: var(--s3);
  min-width: 0;
}
.status-pill {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 9px;
  border-radius: var(--pill);
  background: var(--surface);
  color: var(--muted);
  font-size: var(--text-xs);
  font-weight: 600;
}
.status-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}
.status-pill[data-status="loading"],
.status-pill[data-status="playing"] {
  color: var(--accent);
  background: var(--accent-soft);
}
.status-pill[data-status="playing"] .status-dot {
  animation: live-pulse 1.5s ease-in-out infinite;
}
.status-pill[data-status="ended"] {
  color: var(--success);
  background: var(--success-soft);
}
.status-pill[data-status="failed"] {
  color: var(--error);
  background: var(--error-soft);
}
@keyframes live-pulse {
  50% { opacity: .45; }
}
.video-title {
  flex: 1 1 auto;
  min-width: 0;
  font-size: var(--text-base);
  font-weight: 650;
  color: var(--ink);
  overflow-wrap: anywhere;
}
.video-duration {
  flex: none;
  color: var(--muted);
  font: 600 var(--text-xs)/1.5 var(--mono);
  padding: 2px 8px;
  border-radius: var(--radius-sm);
  background: var(--canvas);
}
.side-column {
  position: relative;
  min-width: 0;
}
.side-card {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  background: var(--paper);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
  overflow: hidden;
}
/* Segmented Control Navigation */
.panel-nav {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  flex: none;
  gap: 3px;
  margin: 8px 8px 0;
  padding: 3px;
  border-radius: calc(var(--radius) + 2px);
  background: var(--surface);
}
.panel-nav button {
  position: relative;
  display: flex;
  justify-content: center;
  align-items: center;
  gap: 5px;
  min-height: 36px;
  padding-inline: 6px;
  border-radius: var(--radius-sm);
  color: var(--muted);
  font-size: 0.78rem;
  font-weight: 600;
  white-space: nowrap;
  transition: background-color var(--dur-fast) var(--ease-out), color var(--dur-fast) var(--ease-out), box-shadow var(--dur-fast) var(--ease-out);
}
.panel-nav svg {
  flex: none;
  width: 14px;
  height: 14px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.75;
  stroke-linecap: round;
}
.panel-nav button:hover {
  color: var(--ink);
}
.panel-nav button[aria-pressed="true"] {
  background: var(--paper);
  color: var(--ink);
  box-shadow: 0 1px 2px rgba(17, 24, 39, 0.08), 0 0 0 1px rgba(17, 24, 39, 0.05);
}
.panel-nav button[aria-pressed="true"] svg {
  color: var(--accent);
}
.panel-nav button:focus-visible {
  box-shadow: 0 0 0 2px var(--accent);
}
.feedback-notice {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--s2);
  padding: var(--s2) var(--s4);
  background: var(--success-soft);
  color: var(--success);
  border-bottom: var(--border);
  font-size: var(--text-xs);
}
.feedback-notice[data-tone="warning"] {
  background: var(--warning-soft);
  color: var(--warning);
}
.feedback-notice .link {
  flex: none;
  font-size: var(--text-xs);
}
.feedback-trigger {
  font-size: var(--text-xs);
  white-space: nowrap;
}
.playlist-meta {
  display: flex;
  justify-content: space-between;
  font-size: var(--text-xs);
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.select-prompt {
  display: grid;
  justify-items: center;
  gap: var(--s4);
  padding: var(--s8) var(--s4);
  font-size: var(--text-sm);
  color: var(--muted);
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
  .side-card {
    position: static;
    max-height: clamp(300px, 55svh, 460px);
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
    padding: 10px 14px;
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    min-height: 0;
  }
  .now-playing {
    flex: 1 1 auto;
    min-width: 0;
    gap: 8px;
  }
  .video-title {
    font-size: var(--text-sm);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .video-duration {
    align-self: center;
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
@media (max-width: 480px) {
  .panel-nav svg { display: none; }
  .panel-nav button {
    font-size: var(--text-xs);
    gap: 0;
    min-height: 48px;
  }
}
</style>
