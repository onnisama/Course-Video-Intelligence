export interface TimelineChapterInput {
  chapter_id: string
  title: string
  summary: string
  start_seconds: number
  end_seconds: number
}

export interface ChapterSegmentVisual {
  id: string
  title: string
  summary: string
  startSeconds: number
  endSeconds: number
  leftPct: number
  widthPct: number
  progressPct: number
  active: boolean
}

export interface SearchHitPinInput {
  video_id: string
  segment_id: string
  start_seconds: number
  text: string
}

export interface SearchHitPinVisual {
  segmentId: string
  startSeconds: number
  text: string
  leftPct: number
}

export interface ReviewProgressSummary {
  totalItems: number
  confirmedItems: number
  remainingItems: number
  percent: number
  readyToPublish: boolean
}

function isValidDuration(value: number | null): value is number {
  return value !== null && Number.isFinite(value) && value > 0
}

export function buildChapterSegments(
  chapters: readonly TimelineChapterInput[],
  durationSeconds: number | null,
  currentTime: number | null,
): ChapterSegmentVisual[] {
  if (!isValidDuration(durationSeconds) || !chapters.length) return []

  const valid = chapters
    .map(ch => {
      if (
        !Number.isFinite(ch.start_seconds) ||
        !Number.isFinite(ch.end_seconds) ||
        ch.start_seconds < 0 ||
        ch.end_seconds <= ch.start_seconds
      ) {
        return null
      }
      const start = Math.max(0, Math.min(durationSeconds, ch.start_seconds))
      const end = Math.max(0, Math.min(durationSeconds, ch.end_seconds))
      if (end <= start) return null
      return {
        id: ch.chapter_id,
        title: ch.title,
        summary: ch.summary,
        startSeconds: start,
        endSeconds: end,
      }
    })
    .filter((item): item is NonNullable<typeof item> => item !== null)
    .sort((a, b) => a.startSeconds - b.startSeconds || a.endSeconds - b.endSeconds)

  if (!valid.length) return []

  // 左闭右开；区间重叠时与 useChapterNavigation 保持一致，优先起点最近的章节。
  let activeId: string | undefined
  if (currentTime !== null && Number.isFinite(currentTime)) {
    for (let i = valid.length - 1; i >= 0; i -= 1) {
      if (valid[i].startSeconds <= currentTime && currentTime < valid[i].endSeconds) {
        activeId = valid[i].id
        break
      }
    }
  }

  return valid.map(item => {
    const span = item.endSeconds - item.startSeconds
    let progressPct = 0
    if (currentTime !== null && Number.isFinite(currentTime)) {
      if (currentTime >= item.endSeconds) progressPct = 100
      else if (currentTime > item.startSeconds) {
        progressPct = Math.max(0, Math.min(100, ((currentTime - item.startSeconds) / span) * 100))
      }
    }
    return {
      ...item,
      leftPct: (item.startSeconds / durationSeconds) * 100,
      widthPct: (span / durationSeconds) * 100,
      progressPct,
      active: item.id === activeId,
    }
  })
}

export function buildSearchHitPins(
  hits: readonly SearchHitPinInput[],
  activeVideoId: string | null,
  durationSeconds: number | null,
): SearchHitPinVisual[] {
  if (!activeVideoId || !isValidDuration(durationSeconds) || !hits.length) return []

  return hits
    .filter(hit => (
      hit.video_id === activeVideoId &&
      Number.isFinite(hit.start_seconds) &&
      hit.start_seconds >= 0 &&
      hit.start_seconds <= durationSeconds
    ))
    .map(hit => {
      const rawPct = (hit.start_seconds / durationSeconds) * 100
      const leftPct = Math.max(0.8, Math.min(99.2, rawPct))
      return {
        segmentId: hit.segment_id,
        startSeconds: hit.start_seconds,
        text: hit.text,
        leftPct,
      }
    })
    .sort((a, b) => a.startSeconds - b.startSeconds)
}

function safeCount(value: number): number {
  return Number.isFinite(value) && value > 0 ? Math.floor(value) : 0
}

export function computeReviewProgress(
  subtitlesTotal: number,
  subtitlesUnconfirmed: number,
  chaptersTotal: number,
  chaptersUnconfirmed: number,
): ReviewProgressSummary {
  const subTotal = safeCount(subtitlesTotal)
  const chapTotal = safeCount(chaptersTotal)
  const totalItems = subTotal + chapTotal
  const subPending = Math.min(subTotal, safeCount(subtitlesUnconfirmed))
  const chapPending = Math.min(chapTotal, safeCount(chaptersUnconfirmed))
  const remainingItems = subPending + chapPending
  const confirmedItems = Math.max(0, totalItems - remainingItems)
  const percent = totalItems > 0
    ? (remainingItems === 0 ? 100 : Math.min(99, Math.round((confirmedItems / totalItems) * 100)))
    : 0
  return {
    totalItems,
    confirmedItems,
    remainingItems,
    percent,
    readyToPublish: subTotal > 0 && chapTotal > 0 && remainingItems === 0,
  }
}

export function nudgeTimestamp(
  rawValue: string | number,
  deltaSeconds: number,
  durationSeconds: number,
): string {
  const parsed = typeof rawValue === 'number' ? rawValue : Number(rawValue.trim())
  const base = Number.isFinite(parsed) && parsed >= 0 ? parsed : 0
  const max = Number.isFinite(durationSeconds) && durationSeconds > 0 ? durationSeconds : Infinity
  const next = Math.max(0, Math.min(max, base + deltaSeconds))
  const rounded = Math.round(next * 10) / 10
  return String(Object.is(rounded, -0) ? 0 : rounded)
}
