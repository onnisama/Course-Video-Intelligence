import { computed, ref, shallowRef, watch } from 'vue'

import { ApiError, type PublishedCourseVideo } from './api.ts'
import { listPublishedSubtitles, type PublishedSubtitleSegment } from './studentSubtitleApi.ts'
import { getSubtitlePosition } from './subtitleSearchApi.ts'
import { formatHitTime } from './useSubtitleSearch.ts'

export interface SubtitlePanelProps {
  courseId: string
  video: PublishedCourseVideo
  currentTime: number | null
  isCurrentSession: () => boolean
  openPosition: (videoId: string, seconds: number, signal: AbortSignal) => Promise<void>
  onLocateStart?: () => void
}

export function formatSubtitleTime(seconds: number): string {
  return formatHitTime(seconds)
}

export function useSubtitlePanel(
  props: SubtitlePanelProps, onDenied: (status: 401 | 403) => void, onUnavailable: (videoId: string) => void,
) {
  const subtitles = shallowRef<PublishedSubtitleSegment[]>([])
  const state = ref<'loading' | 'ready' | 'failed' | 'unavailable' | 'denied'>('loading')
  const notice = ref('')
  const locating = ref('')
  const positionError = ref<{ id: string; message: string; retryable: boolean }>()
  let loadRequest: AbortController | undefined
  let locateRequest: AbortController | undefined

  // 高亮跟随播放器实际时间。区间交叠时，优先显示起点最近的字幕片段。
  const activeId = computed(() => {
    const time = props.currentTime
    if (time === null) return
    const items = subtitles.value
    for (let i = items.length - 1; i >= 0; i--) {
      if (items[i].start_seconds <= time && time < items[i].end_seconds) return items[i].segment_id
    }
  })

  function cancelLocate() {
    locateRequest?.abort()
    locateRequest = undefined
    locating.value = ''
    positionError.value = undefined
  }

  function cancel() {
    loadRequest?.abort()
    loadRequest = undefined
    cancelLocate()
  }

  function beginLoad() {
    cancel()
    notice.value = ''
    loadRequest = new AbortController()
    return loadRequest.signal
  }

  function beginLocate() {
    cancelLocate()
    notice.value = ''
    locateRequest = new AbortController()
    return locateRequest.signal
  }

  function current(signal: AbortSignal, error?: unknown) {
    if (signal.aborted) return false
    const status = props.isCurrentSession() ? (error instanceof ApiError ? error.status : 0) : 401
    if (status !== 401 && status !== 403) return true
    cancel()
    subtitles.value = []
    state.value = 'denied'
    notice.value = status === 401 ? '请重新登录' : '你已无权访问该课程'
    onDenied(status)
    return false
  }

  function videoUnavailable() {
    cancel()
    subtitles.value = []
    state.value = 'unavailable'
    notice.value = '该视频或内容暂不可用'
    onUnavailable(props.video.id)
  }

  async function load(message = '') {
    const signal = beginLoad()
    if (!current(signal)) return
    state.value = 'loading'
    subtitles.value = []
    try {
      const items = await listPublishedSubtitles(props.courseId, props.video.id, signal)
      if (!current(signal)) return
      subtitles.value = items
      notice.value = message
      state.value = 'ready'
    } catch (error) {
      if (!current(signal, error)) return
      if (error instanceof ApiError && error.status === 404) return videoUnavailable()
      state.value = 'failed'
      notice.value = '字幕列表加载失败，请重试'
    }
  }

  async function locate(id: string) {
    const segment = subtitles.value.find(item => item.segment_id === id)
    if (!segment) return
    props.onLocateStart?.()
    const signal = beginLocate()
    if (!current(signal)) return
    const { courseId, video } = props
    locating.value = id
    try {
      const seconds = await getSubtitlePosition(courseId, video.id, id, signal)
      if (!current(signal)) return
      await props.openPosition(video.id, seconds, signal)
      if (!current(signal)) return
      // 起点已修订时，终点、文本和相邻顺序也可能变化，一起重新读取。
      if (seconds !== segment.start_seconds) await load()
    } catch (error) {
      if (!current(signal, error)) return
      const status = error instanceof ApiError ? error.status : 0
      if (error instanceof ApiError && status === 404) {
        if (error.code === 'TARGET_NOT_FOUND') return load('该视频或内容暂不可用，已刷新字幕列表')
        return videoUnavailable()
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

  return { subtitles, state, activeId, locating, notice, positionError, load, locate, cancelLocate }
}
