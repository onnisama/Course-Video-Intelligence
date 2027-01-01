import { computed, ref, watch } from 'vue'

import { ApiError } from './api.ts'
import { formatVideoDuration } from './studentPlayer.ts'
import {
  getSubtitleContext,
  getSubtitlePosition,
  searchSubtitles,
  type ContextItem,
  type SearchHit,
  type SearchPage,
} from './subtitleSearchApi.ts'

interface SearchOptions {
  courseId: string
  isCurrentSession: () => boolean
  hasVideo: (videoId: string) => boolean
  refreshVideos: (hiddenId?: string) => Promise<void>
  openPosition: (videoId: string, seconds: number, signal: AbortSignal) => Promise<void>
  onDenied: (status: 401 | 403) => void
  onLocateStart?: () => void
}

export function formatHitTime(seconds: number): string {
  const millis = Math.round(seconds * 1000)
  const clock = formatVideoDuration(millis / 1000)
  return millis % 1000 ? `${clock}.${String(millis % 1000).padStart(3, '0')}` : String(clock)
}

// Odd entries are literal matches. Vue renders every part as text, including markup in captions.
export function splitMatch(text: string, keyword: string): string[] {
  if (!keyword || keyword.length > text.length) return [text]
  const literal = keyword.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return text.split(new RegExp(`(${literal})`, 'iu'))
}

export function useSubtitleSearch(options: SearchOptions) {
  const input = ref('')
  const keyword = computed(() => input.value.trim())
  const result = ref<SearchPage>()
  const loading = ref(false)
  const error = ref('')
  const requestedPage = ref(1)
  const context = ref<{ id: string; items?: ContextItem[]; error?: string }>()
  const locating = ref('')
  const positionError = ref<{ id: string; message: string }>()
  let query: AbortController | undefined
  let expansion: AbortController | undefined
  let position: AbortController | undefined

  function closeContext() {
    expansion?.abort()
    context.value = undefined
  }

  function clearResults() {
    query?.abort()
    closeContext()
    positionError.value = undefined
    loading.value = false
    result.value = undefined
    error.value = ''
  }

  function reset() {
    position?.abort()
    locating.value = ''
    clearResults()
  }

  function invalidateResults(hiddenVideoId?: string) {
    // A late context 404 invalidates the page, but a jump to a visible video can still finish.
    const target = result.value?.items.find(hit => hit.segment_id === locating.value)
    if (target && target.video_id !== hiddenVideoId && options.hasVideo(target.video_id)) clearResults()
    else reset()
    requestedPage.value = 1
    error.value = '该视频或内容暂不可用'
  }

  watch(keyword, reset, { flush: 'sync' })

  // A playback error can independently refresh the playlist while results are open.
  watch(() => result.value?.items.some(hit => !options.hasVideo(hit.video_id)), missing => {
    if (missing) invalidateResults()
  })

  function current(signal: AbortSignal) {
    if (signal.aborted) return false
    if (options.isCurrentSession()) return true
    reset()
    options.onDenied(401)
    return false
  }

  function denied(failure: unknown) {
    if (!(failure instanceof ApiError) || (failure.status !== 401 && failure.status !== 403)) return false
    reset()
    options.onDenied(failure.status)
    return true
  }

  // An old result is no longer visible. Drop its text and the old total before rechecking the playlist.
  async function unavailable(hit: SearchHit, failure: ApiError) {
    const hiddenVideoId = failure.code === 'VIDEO_NOT_FOUND' ? hit.video_id : undefined
    invalidateResults(hiddenVideoId)
    query = new AbortController()
    const { signal } = query
    try {
      await options.refreshVideos(hiddenVideoId)
    } catch (failure) {
      if (current(signal) && !denied(failure)) error.value = '课程视频暂不可用，请稍后重试'
    }
  }

  async function search(page = 1): Promise<void> {
    reset()
    requestedPage.value = page
    if (!keyword.value) {
      error.value = '请输入关键词'
      return
    }
    query = new AbortController()
    const { signal } = query
    if (!current(signal)) return
    loading.value = true
    try {
      const data = await searchSubtitles(options.courseId, keyword.value, page, signal)
      if (!current(signal)) return
      // The course may have gained a video since the student opened it.
      const missing = () => data.items.some(hit => !options.hasVideo(hit.video_id))
      if (missing()) {
        await options.refreshVideos()
        if (!current(signal)) return
        if (missing()) {
          error.value = '该视频或内容暂不可用'
          return
        }
      }
      if (page > 1 && !data.items.length && data.total) return search(1)
      result.value = data
    } catch (failure) {
      if (!current(signal) || denied(failure)) return
      error.value = failure instanceof ApiError && failure.status === 422
        ? '搜索参数有误，请检查关键词'
        : '字幕搜索暂不可用，请稍后重试'
    } finally {
      if (!signal.aborted) loading.value = false
    }
  }

  async function toggleContext(hit: SearchHit) {
    const id = hit.segment_id
    if (locating.value === id) return
    const collapse = context.value?.id === id && !context.value.error
    closeContext()
    if (collapse) return
    expansion = new AbortController()
    const { signal } = expansion
    if (!current(signal)) return
    context.value = { id }
    try {
      const items = await getSubtitleContext(options.courseId, hit.video_id, id, signal)
      if (!current(signal)) return
      const latest = items.find(item => item.segment_id === id)!
      hit.text = latest.text
      hit.start_seconds = latest.start_seconds
      context.value = { id, items }
    } catch (failure) {
      if (!current(signal) || denied(failure)) return
      if (failure instanceof ApiError && failure.status === 404) return unavailable(hit, failure)
      context.value = { id, error: '上下文暂不可用' }
    }
  }

  function cancelLocate() {
    position?.abort()
    position = undefined
    locating.value = ''
    positionError.value = undefined
  }

  async function locate(hit: SearchHit): Promise<{ ok: true } | { ok: false; cancelled?: boolean; message?: string }> {
    options.onLocateStart?.()
    position?.abort()
    position = new AbortController()
    const { signal } = position
    if (!current(signal)) return { ok: false, cancelled: true }
    const id = hit.segment_id
    if (context.value?.id === id && !context.value.items) closeContext()
    locating.value = id
    positionError.value = undefined
    try {
      // The timestamp on a search page is display data, never a playback target.
      const seconds = await getSubtitlePosition(options.courseId, hit.video_id, id, signal)
      if (!current(signal)) return { ok: false, cancelled: true }
      await options.openPosition(hit.video_id, seconds, signal)
      if (!current(signal)) return { ok: false, cancelled: true }
      if (seconds !== hit.start_seconds && context.value?.id === id) closeContext()
      hit.start_seconds = seconds
      return { ok: true }
    } catch (failure) {
      if (signal.aborted) return { ok: false, cancelled: true }
      if (!current(signal) || denied(failure)) return { ok: false, cancelled: true }
      const status = failure instanceof ApiError ? failure.status : 0
      if (failure instanceof ApiError && status === 404) {
        await unavailable(hit, failure)
        return { ok: false, message: '该视频或内容暂不可用，已刷新课程视频' }
      }
      const message = status === 409 ? '时间点无效，无法跳转'
        : status === 422 ? '定位参数有误，请刷新' : '视频暂不可用，请稍后重试'
      positionError.value = { id, message }
      return { ok: false, message }
    } finally {
      if (!signal.aborted) locating.value = ''
    }
  }

  return {
    input, keyword, result, loading, error, requestedPage, context, locating, positionError,
    search, toggleContext, locate, cancelLocate, reset,
  }
}
