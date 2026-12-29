import { ApiError, isRecord, isResourceId, request, studentCoursePath } from './api.ts'

export interface SearchHit {
  video_id: string
  video_title: string
  segment_id: string
  text: string
  start_seconds: number
}

export interface SearchPage {
  items: SearchHit[]
  page: number
  page_size: number
  total: number
}

export interface ContextItem {
  segment_id: string
  text: string
  start_seconds: number
  end_seconds: number
}

const PAGE_SIZE = 20

function validText(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0 && !value.includes('\0')
}

function validSeconds(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
}

async function read(path: string, signal: AbortSignal): Promise<unknown> {
  signal.throwIfAborted()
  const response = await request(path, { cache: 'no-store', signal })
  const payload: unknown = await response.json()
  signal.throwIfAborted()
  return payload
}

function segmentPath(courseId: string, videoId: string, segmentId: string): string {
  if (!isResourceId(videoId) || !isResourceId(segmentId)) throw new ApiError(422, 'INVALID_REQUEST')
  return `${studentCoursePath(courseId)}/videos/${videoId}/subtitle-segments/${segmentId}`
}

function readHit(value: unknown): SearchHit {
  if (!isRecord(value)) throw new Error('无法识别字幕检索结果')
  const { video_id, video_title, segment_id, text, start_seconds } = value
  if (!isResourceId(video_id) || !isResourceId(segment_id) || !validText(video_title) ||
      !validText(text) || !validSeconds(start_seconds)) throw new Error('无法识别字幕检索结果')
  return { video_id, video_title, segment_id, text, start_seconds }
}

export async function searchSubtitles(
  courseId: string, keyword: string, page: number, signal: AbortSignal,
): Promise<SearchPage> {
  if (!validText(keyword) || !Number.isSafeInteger(page) || page < 1) throw new ApiError(422, 'INVALID_REQUEST')
  const query = new URLSearchParams({ keyword: keyword.trim(), page: String(page), page_size: String(PAGE_SIZE) })
  const data = await read(`${studentCoursePath(courseId)}/subtitle-search?${query}`, signal)
  if (!isRecord(data) || !Array.isArray(data.items) || data.page !== page || data.page_size !== PAGE_SIZE ||
      typeof data.total !== 'number' || !Number.isSafeInteger(data.total) || data.total < 0 ||
      data.items.length !== Math.min(PAGE_SIZE, Math.max(0, data.total - (page - 1) * PAGE_SIZE))) {
    throw new Error('字幕检索分页数据不一致')
  }
  const items = data.items.map(readHit)
  if (new Set(items.map(item => item.segment_id.toLowerCase())).size !== items.length) {
    throw new Error('字幕检索结果重复')
  }
  return { items, page, page_size: PAGE_SIZE, total: data.total }
}

function readContextItem(value: unknown, videoId: string): ContextItem {
  if (!isRecord(value) || ('video_id' in value && value.video_id !== videoId)) {
    throw new Error('无法识别上下文字幕')
  }
  const { segment_id, text, start_seconds, end_seconds } = value
  if (!isResourceId(segment_id) || !validText(text) || !validSeconds(start_seconds) ||
      !validSeconds(end_seconds) || end_seconds <= start_seconds) throw new Error('无法识别上下文字幕')
  return { segment_id, text, start_seconds, end_seconds }
}

export async function getSubtitleContext(
  courseId: string, videoId: string, segmentId: string, signal: AbortSignal,
): Promise<ContextItem[]> {
  const data = await read(`${segmentPath(courseId, videoId, segmentId)}/context`, signal)
  if (!isRecord(data) || data.video_id !== videoId || data.hit_segment_id !== segmentId ||
      !Array.isArray(data.items) || data.items.length < 1 || data.items.length > 3) {
    throw new Error('字幕上下文与目标不一致')
  }
  // 保留服务端对同起点字幕的排序。命中前后各最多一条，首尾和单条字幕不补齐。
  const items = data.items.map(item => readContextItem(item, videoId))
  const hit = items.findIndex(item => item.segment_id === segmentId)
  if (hit < 0 || hit > 1 || items.length - 1 - hit > 1 ||
      new Set(items.map(item => item.segment_id.toLowerCase())).size !== items.length ||
      items.some((item, i) => i > 0 && item.start_seconds < items[i - 1].start_seconds)) {
    throw new Error('字幕上下文顺序或相邻关系无效')
  }
  return items
}

export async function getSubtitlePosition(
  courseId: string, videoId: string, segmentId: string, signal: AbortSignal,
): Promise<number> {
  const data = await read(`${segmentPath(courseId, videoId, segmentId)}/position`, signal)
  if (!isRecord(data) || data.segment_id !== segmentId || ('video_id' in data && data.video_id !== videoId) ||
      !validSeconds(data.start_seconds)) {
    throw new ApiError(409, 'INVALID_POSITION')
  }
  return data.start_seconds
}
