import { computed, ref, shallowRef, watch } from 'vue'

import { ApiError, type PublishedCourseVideo } from './api.ts'
import { getChapterPosition, listPublishedChapters, type PublishedChapter } from './chapterApi.ts'
import { formatVideoDuration } from './studentPlayer.ts'

export interface ChapterPanelProps {
  courseId: string
  video: PublishedCourseVideo
  currentTime: number | null
  isCurrentSession: () => boolean
  openPosition: (videoId: string, seconds: number, signal: AbortSignal) => Promise<void>
  refreshVideos: (hiddenId?: string) => Promise<void>
}

export function formatChapterTime(seconds: number): string {
  // 只有目录文案取整，定位和高亮直接使用接口返回的秒数。
  return formatVideoDuration(seconds) ?? '—'
}

export function useChapterNavigation(props: ChapterPanelProps, onDenied: (status: 401 | 403) => void) {
  const chapters = shallowRef<PublishedChapter[]>([])
  const state = ref<'loading' | 'ready' | 'failed' | 'unavailable' | 'refreshFailed' | 'denied'>('loading')
  const notice = ref('')
  const locating = ref('')
  const positionError = ref<{ id: string; message: string; retryable: boolean }>()
  let request: AbortController | undefined

  // 高亮跟随播放器实际时间。区间交叠时，优先显示起点最近的章节。
  const activeId = computed(() => {
    const time = props.currentTime
    if (time === null) return
    const items = chapters.value
    for (let i = items.length - 1; i >= 0; i--) {
      if (items[i].start_seconds <= time && time < items[i].end_seconds) return items[i].chapter_id
    }
  })

  function cancel() {
    request?.abort()
    locating.value = ''
    positionError.value = undefined
  }

  function begin() {
    cancel()
    notice.value = ''
    request = new AbortController()
    return request.signal
  }

  function current(signal: AbortSignal, error?: unknown) {
    if (signal.aborted) return false
    const status = props.isCurrentSession() ? (error instanceof ApiError ? error.status : 0) : 401
    if (status !== 401 && status !== 403) return true
    cancel()
    chapters.value = []
    state.value = 'denied'
    notice.value = status === 401 ? '请重新登录' : '你已无权访问该课程'
    onDenied(status)
    return false
  }

  async function refreshPlaylist() {
    const signal = begin()
    if (!current(signal)) return
    chapters.value = []
    state.value = 'unavailable'
    notice.value = '该视频或内容暂不可用'
    try {
      await props.refreshVideos(props.video.id)
    } catch (error) {
      if (!current(signal, error)) return
      state.value = 'refreshFailed'
      notice.value = '该视频暂不可用，课程合集刷新失败'
    }
  }

  async function load(message = '') {
    const signal = begin()
    if (!current(signal)) return
    state.value = 'loading'
    chapters.value = []
    try {
      const items = await listPublishedChapters(props.courseId, props.video.id, signal)
      if (!current(signal)) return
      chapters.value = items
      notice.value = message
      state.value = 'ready'
    } catch (error) {
      if (!current(signal, error)) return
      if (error instanceof ApiError && error.status === 404) return refreshPlaylist()
      state.value = 'failed'
      notice.value = '章节目录加载失败，请重试'
    }
  }

  async function locate(id: string) {
    const chapter = chapters.value.find(item => item.chapter_id === id)
    if (!chapter) return
    const signal = begin()
    if (!current(signal)) return
    const { courseId, video } = props
    locating.value = id
    try {
      const seconds = await getChapterPosition(courseId, video.id, id, signal)
      if (!current(signal)) return
      if (video.durationSeconds === null || !Number.isFinite(video.durationSeconds) ||
          seconds >= video.durationSeconds) throw new ApiError(409, 'INVALID_POSITION')
      await props.openPosition(video.id, seconds, signal)
      if (!current(signal)) return
      // 起点已修订时，终点、摘要和相邻区间也可能变化，一起重新读取。
      if (seconds !== chapter.start_seconds) await load()
    } catch (error) {
      if (!current(signal, error)) return
      const status = error instanceof ApiError ? error.status : 0
      if (error instanceof ApiError && status === 404) {
        if (error.code === 'TARGET_NOT_FOUND') return load('该视频或内容暂不可用，已刷新章节目录')
        return refreshPlaylist()
      }
      const message = status === 409 ? '时间点无效，无法跳转'
        : status === 422 ? '定位参数有误，请刷新' : '视频暂不可用，请稍后重试'
      positionError.value = { id, message, retryable: status !== 409 && status !== 422 }
    } finally {
      if (!signal.aborted) locating.value = ''
    }
  }

  // 切换课程、视频或关闭面板时，同时取消查询和仍在等待媒体就绪的跳转。
  watch([() => props.courseId, () => props.video.id], (_next, _previous, onCleanup) => {
    onCleanup(cancel)
    void load()
  }, { immediate: true })

  return { chapters, state, activeId, locating, notice, positionError, load, locate, refreshPlaylist }
}
