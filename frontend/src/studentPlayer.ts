import { computed, ref } from 'vue'

import { ApiError, type CourseListItem, type PublishedCourseVideo } from './api.ts'

function apiErrorStatus(error: unknown): number | null {
  if (!(error instanceof Error) || error.name !== 'ApiError') return null
  const status = (error as { status?: unknown }).status
  return typeof status === 'number' ? status : null
}

export type StudentCourseView =
  | { kind: 'loading' | 'unavailable' | 'error' }
  | {
      kind: 'course'
      course: CourseListItem
      videos: PublishedCourseVideo[] | null
      videoError?: boolean
      videoUnavailable?: boolean
    }

export type PlaybackStatus = 'idle' | 'loading' | 'playing' | 'paused' | 'ended' | 'failed'

export interface PlaybackStatusDisplay {
  stageLabel: string
  playlistLabel: string
  ariaPrefix: string
  ariaSuffix?: string
}

const PLAYBACK_STATUS_DISPLAY: Record<Exclude<PlaybackStatus, 'idle'>, PlaybackStatusDisplay> = {
  loading: { stageLabel: '加载中', playlistLabel: '加载中', ariaPrefix: '正在加载' },
  playing: { stageLabel: '正在播放', playlistLabel: '播放中', ariaPrefix: '正在播放' },
  paused: { stageLabel: '已暂停', playlistLabel: '已暂停', ariaPrefix: '已暂停' },
  ended: { stageLabel: '已播完', playlistLabel: '已播完', ariaPrefix: '已播完' },
  failed: { stageLabel: '播放失败', playlistLabel: '播放失败', ariaPrefix: '播放失败', ariaSuffix: '，点击重试' },
}

export function getPlaybackStatusDisplay(status: PlaybackStatus): PlaybackStatusDisplay {
  if (status === 'idle') return PLAYBACK_STATUS_DISPLAY.loading
  return PLAYBACK_STATUS_DISPLAY[status]
}

export function formatPlaylistItemAriaLabel(
  title: string,
  selected: boolean,
  status: PlaybackStatus,
): string {
  if (!selected) return `播放 ${title}`
  const display = getPlaybackStatusDisplay(status)
  return `${display.ariaPrefix} ${title}${display.ariaSuffix ?? ''}`
}

/**
 * Derive playback status from media element state without reporting 'playing'
 * before media frames are ready (HAVE_FUTURE_DATA = 3).
 */
export function resolveMediaPlaybackStatus(media: {
  paused: boolean
  ended: boolean
  readyState: number
}): Exclude<PlaybackStatus, 'idle' | 'failed'> {
  if (media.ended) return 'ended'
  if (media.paused) return 'paused'
  return media.readyState >= 3 ? 'playing' : 'loading'
}

/**
 * Compute minimal vertical scroll delta to keep an item visible within a container or viewport.
 * Returns 0 when the item is already comfortably inside the visible bounds.
 */
export function computeScrollAdjustment(
  itemTop: number,
  itemBottom: number,
  containerSize: number,
  margin = 8,
): number {
  if (
    !Number.isFinite(itemTop) ||
    !Number.isFinite(itemBottom) ||
    !Number.isFinite(containerSize) ||
    containerSize <= 0
  ) {
    return 0
  }
  const itemHeight = Math.max(0, itemBottom - itemTop)
  if (itemHeight >= containerSize) {
    return itemTop < 0 || itemTop > margin ? itemTop : 0
  }
  const safeMargin = Math.max(0, Math.min(margin, (containerSize - itemHeight) / 2))
  if (itemTop < safeMargin) {
    return itemTop - safeMargin
  }
  if (itemBottom > containerSize - safeMargin) {
    return itemBottom - (containerSize - safeMargin)
  }
  return 0
}

export interface StudentCoursePlayerOptions {
  getCourseDetail: (courseId: string, signal?: AbortSignal) => Promise<CourseListItem>
  listPublishedVideos: (courseId: string, signal?: AbortSignal) => Promise<PublishedCourseVideo[]>
  onSessionExpired?: () => void
  onVerified?: (verified: boolean) => void
}

/**
 * Format a known video duration.
 * Returns null when duration is missing or invalid so callers never render fake durations.
 */
export function formatVideoDuration(seconds: number | null): string | null {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return null
  const totalSeconds = Math.floor(seconds)
  const hours = Math.floor(totalSeconds / 3600)
  const minutes = Math.floor((totalSeconds % 3600) / 60)
  const remainderSeconds = totalSeconds % 60
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, '0')}:${String(remainderSeconds).padStart(2, '0')}`
  }
  return `${minutes}:${String(remainderSeconds).padStart(2, '0')}`
}

/**
 * Compute dynamic seek step: 1% of video duration, clamped to [1s, 5s].
 */
export function computeSeekStep(duration: number): number {
  if (!Number.isFinite(duration) || duration <= 0) return 1
  return Math.min(5, Math.max(1, duration * 0.01))
}

/**
 * Compute clamped target playback time when seeking backward (-1) or forward (+1).
 * Returns null when current time or duration is unavailable.
 */
export function computeSeekTarget(
  currentTime: number,
  duration: number,
  direction: -1 | 1,
): number | null {
  if (!Number.isFinite(currentTime) || !Number.isFinite(duration) || duration <= 0) return null
  const step = computeSeekStep(duration)
  return Math.min(duration, Math.max(0, currentTime + direction * step))
}

function waitForMedia(
  media: HTMLVideoElement, event: 'loadedmetadata' | 'seeked', signal: AbortSignal,
  start?: () => void,
) {
  signal.throwIfAborted()
  return new Promise<void>((resolve, reject) => {
    const handlers = new AbortController()
    const options = { signal: handlers.signal }
    const timeout = setTimeout(failed, 15000)
    function cleanup() {
      clearTimeout(timeout)
      handlers.abort()
    }
    function failed() {
      cleanup()
      reject(new ApiError(503))
    }
    media.addEventListener(event, () => {
      // A cancelled seek can finish while the next one is still in progress.
      if (event === 'seeked' && media.seeking) return
      cleanup()
      resolve()
    }, options)
    media.addEventListener('error', failed, options)
    signal.addEventListener('abort', failed, options)
    try {
      start?.()
    } catch {
      failed()
    }
  })
}

/** 字幕和章节共用。切换视频前先在目标媒体上核实起点，保持暂停并等待实际定位完成。 */
export async function seekToPosition(
  media: HTMLVideoElement, seconds: number, signal: AbortSignal, verifyTarget: () => void,
) {
  signal.throwIfAborted()
  if (!Number.isFinite(seconds) || seconds < 0) throw new ApiError(409, 'INVALID_POSITION')
  if (media.error) throw new ApiError(503)
  if (media.readyState < 1) await waitForMedia(media, 'loadedmetadata', signal)
  signal.throwIfAborted()
  verifyTarget()
  if (!Number.isFinite(media.duration) || seconds >= media.duration) {
    throw new ApiError(409, 'INVALID_POSITION')
  }
  await waitForMedia(media, 'seeked', signal, () => {
    media.autoplay = false
    media.pause()
    media.currentTime = seconds
  })
  signal.throwIfAborted()
  verifyTarget()
  if (!Number.isFinite(media.currentTime) || Math.abs(media.currentTime - seconds) > 1) {
    throw new ApiError(503)
  }
}

/**
 * Compute target playlist focus index for keyboard navigation keys.
 * Returns null for keys that are not playlist navigation commands.
 */
export function nextPlaylistIndex(currentIndex: number, total: number, key: string): number | null {
  if (total <= 0) return null
  switch (key) {
    case 'ArrowDown':
      return currentIndex < 0 ? 0 : Math.min(total - 1, currentIndex + 1)
    case 'ArrowUp':
      return currentIndex < 0 ? 0 : Math.max(0, currentIndex - 1)
    case 'Home':
      return 0
    case 'End':
      return total - 1
    default:
      return null
  }
}

export function useStudentCoursePlayer(options: StudentCoursePlayerOptions) {
  const view = ref<StudentCourseView>({ kind: 'loading' })
  const selectedVideoId = ref<string | null>(null)
  const playbackStatus = ref<PlaybackStatus>('idle')
  const playbackAttempt = ref(0)

  let requestId = 0
  let activeController: AbortController | null = null

  const videos = computed<PublishedCourseVideo[]>(() =>
    view.value.kind === 'course' && view.value.videos ? view.value.videos : [],
  )

  const selectedVideo = computed<PublishedCourseVideo | null>(() => {
    if (!selectedVideoId.value) return null
    return videos.value.find(video => video.id === selectedVideoId.value) ?? null
  })

  const selectedIndex = computed<number>(() => {
    if (!selectedVideoId.value) return -1
    return videos.value.findIndex(video => video.id === selectedVideoId.value)
  })

  const playbackFailed = computed<boolean>(() => playbackStatus.value === 'failed')

  async function loadCourse(courseId: string): Promise<void> {
    activeController?.abort()
    const controller = new AbortController()
    activeController = controller
    const currentRequest = ++requestId

    options.onVerified?.(false)
    view.value = { kind: 'loading' }
    selectedVideoId.value = null
    playbackStatus.value = 'idle'

    let course: CourseListItem | undefined
    try {
      const detail = await options.getCourseDetail(courseId, controller.signal)
      if (currentRequest !== requestId || controller.signal.aborted) return
      if (detail.role !== 'student') {
        view.value = { kind: 'unavailable' }
        return
      }

      options.onVerified?.(true)
      course = detail
      view.value = { kind: 'course', course, videos: null }

      const published = await options.listPublishedVideos(course.id, controller.signal)
      if (currentRequest !== requestId || controller.signal.aborted) return
      view.value = { kind: 'course', course, videos: published }
    } catch (error) {
      if (currentRequest !== requestId || controller.signal.aborted) return
      const status = apiErrorStatus(error)
      if (status === 401) {
        options.onSessionExpired?.()
      } else if (status === 403 || (!course && status === 422)) {
        denyAccess()
      } else if (course) {
        view.value = { kind: 'course', course, videos: null, videoError: true }
      } else {
        view.value = { kind: 'error' }
      }
    } finally {
      if (activeController === controller) activeController = null
    }
  }

  function denyAccess() {
    dispose()
    options.onVerified?.(false)
    selectedVideoId.value = null
    playbackStatus.value = 'idle'
    view.value = { kind: 'unavailable' }
  }

  // null means a video was removed and the replacement list is still unknown.
  function updatePublished(videos: PublishedCourseVideo[] | null) {
    if (view.value.kind !== 'course') return
    if (!videos || (selectedVideoId.value && !videos.some(video => video.id === selectedVideoId.value))) {
      view.value.videoUnavailable = true
      selectedVideoId.value = null
      playbackStatus.value = 'idle'
    }
    view.value.videoError = false
    view.value.videos = videos
  }

  function markRefreshFailed() {
    if (view.value.kind === 'course' && view.value.videos === null) view.value.videoError = true
  }

  // 只纠正已显示的旧时长，列表返回 null 的视频仍按约定隐藏时长。
  function syncSelectedDuration(seconds: number) {
    const video = selectedVideo.value
    if (!video || video.durationSeconds === null || !Number.isFinite(seconds) || seconds <= 0) return
    video.durationSeconds = seconds
  }

  function selectVideo(videoId: string): boolean {
    if (view.value.kind !== 'course' || !view.value.videos) return false
    const target = view.value.videos.find(video => video.id === videoId)
    if (!target) return false
    view.value.videoUnavailable = false
    if (selectedVideoId.value === target.id) {
      if (playbackStatus.value !== 'failed') return false
      playbackStatus.value = 'loading'
      playbackAttempt.value++
      return true
    }
    selectedVideoId.value = target.id
    playbackStatus.value = 'loading'
    playbackAttempt.value++
    return true
  }

  function setPlaybackStatus(status: Exclude<PlaybackStatus, 'idle'>): void {
    if (!selectedVideo.value) return
    if (playbackStatus.value === 'failed' && status !== 'failed') return
    playbackStatus.value = status
  }

  function markPlaybackFailed(): void {
    setPlaybackStatus('failed')
  }

  function dispose(): void {
    requestId++
    activeController?.abort()
    activeController = null
  }

  return {
    view,
    videos,
    selectedVideoId,
    selectedVideo,
    selectedIndex,
    playbackStatus,
    playbackFailed,
    playbackAttempt,
    loadCourse,
    denyAccess,
    updatePublished,
    markRefreshFailed,
    syncSelectedDuration,
    selectVideo,
    setPlaybackStatus,
    markPlaybackFailed,
    dispose,
  }
}
