import { isRecord, isResourceId, videoTransport } from './api.ts'

export interface PublishedSubtitleSegment {
  segment_id: string
  sequence_no: number
  text: string
  start_seconds: number
  end_seconds: number
  ai_generated: boolean
  confirmation: 'confirmed'
}

function validSeconds(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
}

function validText(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0 && !value.includes('\0')
}

function readSubtitleSegment(value: unknown, videoId: string): PublishedSubtitleSegment {
  if (!isRecord(value) || ('video_id' in value && value.video_id !== videoId)) {
    throw new Error('字幕与视频不匹配')
  }
  const { segment_id, sequence_no, text, start_seconds, end_seconds, ai_generated, confirmation } = value
  if (!isResourceId(segment_id) || typeof sequence_no !== 'number' || !Number.isSafeInteger(sequence_no) ||
      sequence_no < 1 || !validText(text) ||
      !validSeconds(start_seconds) || !validSeconds(end_seconds) || end_seconds <= start_seconds ||
      typeof ai_generated !== 'boolean' || confirmation !== 'confirmed') {
    throw new Error('无法识别已发布字幕')
  }
  return { segment_id, sequence_no, text, start_seconds, end_seconds, ai_generated, confirmation }
}

export async function listPublishedSubtitles(
  courseId: string, videoId: string, signal: AbortSignal,
): Promise<PublishedSubtitleSegment[]> {
  signal.throwIfAborted()
  const data = await videoTransport({ courseId, id: videoId }).json<unknown>('subtitle-segments', signal)
  signal.throwIfAborted()
  if (!isRecord(data) || data.video_id !== videoId || !Array.isArray(data.items)) {
    throw new Error('无法识别当前视频的字幕列表')
  }
  const items = data.items.map(item => readSubtitleSegment(item, videoId))
  const ids = new Set<string>()
  for (const [index, item] of items.entries()) {
    const previous = items[index - 1]
    const key = item.segment_id.toLowerCase()
    if (ids.has(key) || (previous && (item.start_seconds < previous.start_seconds ||
        (item.start_seconds === previous.start_seconds && item.sequence_no <= previous.sequence_no)))) {
      throw new Error('字幕重复或顺序无效')
    }
    ids.add(key)
  }
  return items
}
