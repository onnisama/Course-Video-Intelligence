import { ApiError, isRecord, isResourceId, videoTransport } from './api.ts'

export interface PublishedChapter {
  chapter_id: string
  sequence_no: number
  title: string
  summary: string
  start_seconds: number
  end_seconds: number
  ai_generated: boolean
  confirmation: 'confirmed'
}

function validSeconds(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
}

function validText(value: unknown, limit: number): value is string {
  return typeof value === 'string' && !!value.trim() && !value.includes('\0') && [...value].length <= limit
}

function readChapter(value: unknown, videoId: string): PublishedChapter {
  if (!isRecord(value) || ('video_id' in value && value.video_id !== videoId)) {
    throw new Error('章节与视频不匹配')
  }
  const { chapter_id, sequence_no, title, summary, start_seconds, end_seconds, ai_generated, confirmation } = value
  if (!isResourceId(chapter_id) || typeof sequence_no !== 'number' || !Number.isSafeInteger(sequence_no) ||
      sequence_no < 1 || !validText(title, 200) || !validText(summary, 2000) ||
      !validSeconds(start_seconds) || !validSeconds(end_seconds) || end_seconds <= start_seconds ||
      typeof ai_generated !== 'boolean' || confirmation !== 'confirmed') {
    throw new Error('无法识别已发布章节')
  }
  return { chapter_id, sequence_no, title, summary, start_seconds, end_seconds, ai_generated, confirmation }
}

export async function listPublishedChapters(
  courseId: string, videoId: string, signal: AbortSignal,
): Promise<PublishedChapter[]> {
  signal.throwIfAborted()
  const data = await videoTransport({ courseId, id: videoId }).json<unknown>('chapters', signal)
  signal.throwIfAborted()
  if (!isRecord(data) || data.video_id !== videoId || !Array.isArray(data.items)) {
    throw new Error('无法识别当前视频的章节目录')
  }
  const items = data.items.map(item => readChapter(item, videoId))
  const ids = new Set<string>()
  for (const [index, item] of items.entries()) {
    const previous = items[index - 1]
    const key = item.chapter_id.toLowerCase()
    if (ids.has(key) || (previous && (item.start_seconds < previous.start_seconds ||
        (item.start_seconds === previous.start_seconds && item.sequence_no <= previous.sequence_no)))) {
      throw new Error('章节重复或顺序无效')
    }
    ids.add(key)
  }
  return items
}

export async function getChapterPosition(
  courseId: string, videoId: string, chapterId: string, signal: AbortSignal,
): Promise<number> {
  signal.throwIfAborted()
  if (!isResourceId(chapterId)) throw new ApiError(422, 'INVALID_REQUEST')
  const data = await videoTransport({ courseId, id: videoId })
    .json<unknown>(`chapters/${chapterId}/position`, signal)
  signal.throwIfAborted()
  if (!isRecord(data) || data.chapter_id !== chapterId ||
      ('video_id' in data && data.video_id !== videoId) || !validSeconds(data.start_seconds)) {
    throw new ApiError(409, 'INVALID_POSITION')
  }
  return data.start_seconds
}
