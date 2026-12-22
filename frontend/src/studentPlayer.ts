import { computed, ref } from 'vue'

import type { CourseListItem, PublishedCourseVideo } from './api'

function apiErrorStatus(error: unknown): number | null {
  if (!(error instanceof Error) || error.name !== 'ApiError') return null
  const status = (error as { status?: unknown }).status
  return typeof status === 'number' ? status : null
}

export type StudentCourseView =
  | { kind: 'loading' | 'unavailable' | 'error' }
  | { kind: 'course'; course: CourseListItem; videos: PublishedCourseVideo[] | null; videoError?: boolean }

export interface StudentCoursePlayerOptions {
  getCourseDetail: (courseId: string, signal?: AbortSignal) => Promise<CourseListItem>
  listPublishedVideos: (courseId: string, signal?: AbortSignal) => Promise<PublishedCourseVideo[]>
  onSessionExpired?: () => void
  onVerified?: (verified: boolean) => void
}

/**
 * Format video duration when provided by the backend.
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
  const playbackFailed = ref(false)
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

  async function loadCourse(courseId: string): Promise<void> {
    activeController?.abort()
    const controller = new AbortController()
    activeController = controller
    const currentRequest = ++requestId

    options.onVerified?.(false)
    view.value = { kind: 'loading' }
    selectedVideoId.value = null
    playbackFailed.value = false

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
        options.onVerified?.(false)
        selectedVideoId.value = null
        view.value = { kind: 'unavailable' }
      } else if (course) {
        view.value = { kind: 'course', course, videos: null, videoError: true }
      } else {
        view.value = { kind: 'error' }
      }
    } finally {
      if (activeController === controller) activeController = null
    }
  }

  function selectVideo(videoId: string): boolean {
    if (view.value.kind !== 'course' || !view.value.videos) return false
    const target = view.value.videos.find(video => video.id === videoId)
    if (!target) return false
    if (selectedVideoId.value === target.id) {
      if (!playbackFailed.value) return false
      playbackFailed.value = false
      playbackAttempt.value++
      return true
    }
    selectedVideoId.value = target.id
    playbackFailed.value = false
    playbackAttempt.value++
    return true
  }

  function markPlaybackFailed(): void {
    if (selectedVideo.value) playbackFailed.value = true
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
    playbackFailed,
    playbackAttempt,
    loadCourse,
    selectVideo,
    markPlaybackFailed,
    dispose,
  }
}
