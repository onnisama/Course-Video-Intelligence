import type { videoTransport } from './api'
import type { GenerationAttempt } from './generation'

export type Kind = 'subtitle_segment' | 'chapter'
export interface Counts { subtitle_segment: number; chapter: number }
export interface Timed {
  sequence_no: number
  start_seconds: number
  end_seconds: number
  version: number
  confirmation: 'pending' | 'confirmed'
}
export interface Subtitle extends Timed { segment_id: string; text: string }
export interface Chapter extends Timed { chapter_id: string; title: string; summary: string }
export type Entry = Subtitle | Chapter
export interface Video {
  video_id: string
  title: string
  video_status: 'pending_review' | 'published'
  duration_seconds: number
  content_version: number
  published_at: string | null
}
export interface Page<T> { page: number; page_size: number; items: T[]; total: number }
export interface Revision {
  revision_id: string
  action: 'edit' | 'confirm' | 'publish'
  target_type: Kind | 'video'
  target_id: string
  operator: string
  operated_at: string
}
interface Submission {
  submission_id: string
  submitted_by: string
  submitted_at: string
}
export interface ReviewPage {
  video: Video
  generation: Pick<GenerationAttempt, 'progress' | 'failure_reason' | 'attempt_no' | 'finished_at'> | null
  unconfirmed: Counts
  subtitle_segments: Page<Subtitle>
  chapters: Page<Chapter>
  last_submission: Submission | null
  revisions: Revision[]
}
export interface Manuscript extends Omit<ReviewPage, 'subtitle_segments' | 'chapters'> {
  subtitles: Subtitle[]
  chapters: Chapter[]
}
interface Change {
  expected_version: number
  acknowledge_access_suspension?: true
  start_seconds?: number
  end_seconds?: number
}
export type SubtitleEdit = Change & { text?: string }
export type ChapterEdit = Change & { title?: string; summary?: string }
interface SaveResult {
  video_status: 'pending_review'
  content_version: number
  access_suspended: boolean
  unconfirmed: Counts
}
export type Confirmation = { target_type: Kind } & (
  { targets: { id: string; expected_version: number }[] } |
  { confirm_all: true; expected_content_version: number }
)

export function entryId(item: Entry): string {
  return 'segment_id' in item ? item.segment_id : item.chapter_id
}

export function chronological<T extends Entry>(items: T[]): T[] {
  return items.slice().sort((a, b) => a.start_seconds - b.start_seconds || a.sequence_no - b.sequence_no)
}

type Read = (segment: number, chapter: number, signal: AbortSignal) => Promise<ReviewPage>

// 两个分页游标分别到达末页后停下。跨页期间有人修订时放弃整份快照并重读一次。
export async function loadManuscript(read: Read, id: string, signal: AbortSignal): Promise<Manuscript> {
  for (let attempt = 0; attempt < 2; attempt++) {
    const subtitles = new Map<string, Subtitle>()
    const chapters = new Map<string, Chapter>()
    let s = 1, c = 1
    let version: number | undefined
    while (true) {
      signal.throwIfAborted()
      const page = await read(s, c, signal)
      signal.throwIfAborted()
      const { subtitle_segments: lines, chapters: sections, ...meta } = page
      if (meta.video.video_id !== id || !Number.isFinite(meta.video.duration_seconds) ||
          !Number.isSafeInteger(meta.video.content_version) || !['published', 'pending_review'].includes(meta.video.video_status) ||
          lines.page !== s || sections.page !== c ||
          lines.page_size < 1 || sections.page_size < 1) throw new Error('审核数据不一致')
      if (version !== undefined && version !== meta.video.content_version) break
      version = meta.video.content_version
      for (const line of lines.items) subtitles.set(line.segment_id, line)
      for (const chapter of sections.items) chapters.set(chapter.chapter_id, chapter)
      const moreLines = s * lines.page_size < lines.total
      const moreChapters = c * sections.page_size < sections.total
      if (!moreLines && !moreChapters) {
        if (subtitles.size !== lines.total || chapters.size !== sections.total) break
        return { ...meta, subtitles: chronological([...subtitles.values()]), chapters: chronological([...chapters.values()]) }
      }
      if ((moreLines && !lines.items.length) || (moreChapters && !sections.items.length)) break
      if (moreLines) s++
      if (moreChapters) c++
    }
  }
  throw new Error('审核内容发生变化，请重新读取。')
}

export function reviewApi(transport: ReturnType<typeof videoTransport>, id: string) {
  const { json, preview } = transport
  const read: Read = (s, c, signal) =>
    json(`review?segment_page=${s}&chapter_page=${c}&page_size=200`, signal)
  return {
    preview,
    load: (signal: AbortSignal) => loadManuscript(read, id, signal),
    async summary(signal: AbortSignal) {
      const page = await json<ReviewPage>('review?segment_page=1&chapter_page=1&page_size=1', signal)
      if (page.video.video_id !== id || !Array.isArray(page.revisions)) throw new Error('审核记录不一致')
      return page
    },
    subtitle: (id: string, edit: SubtitleEdit, signal: AbortSignal) =>
      json<SaveResult & { segment: Subtitle & { updated_at: string } }>(
        'subtitle-segments/' + encodeURIComponent(id), signal, 'PATCH', edit),
    chapter: (id: string, edit: ChapterEdit, signal: AbortSignal) =>
      json<SaveResult & { chapter: Chapter & { updated_at: string } }>(
        'chapters/' + encodeURIComponent(id), signal, 'PATCH', edit),
    confirm: (body: Confirmation, signal: AbortSignal) =>
      json<{ confirmed_count: number; unconfirmed: Counts }>('review/confirmations', signal, 'POST', body),
    submit: (signal: AbortSignal) =>
      json<Submission & { video_id: string; unconfirmed: Counts }>('review/submissions', signal, 'POST'),
    publish: (signal: AbortSignal) =>
      json<{ video_id: string; video_status: 'published'; published_at: string }>('publication', signal, 'POST'),
  }
}
