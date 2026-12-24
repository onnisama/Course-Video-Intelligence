import type { Entry, ChapterEdit, SubtitleEdit } from './reviewApi'

export function timecode(seconds: number): string {
  const tenths = Math.max(0, Math.round(seconds * 10))
  const pad = (n: number) => String(Math.floor(n)).padStart(2, '0')
  const hours = Math.floor(tenths / 36000)
  return (hours ? pad(hours) + ':' : '') + pad(tenths / 600 % 60) + ':' + pad(tenths / 10 % 60) + '.' + tenths % 10
}

export function reviewBadges(item: Entry) {
  return [
    { status: 'generated', label: 'AI 生成' },
    ...(item.version > 1 ? [{ status: 'revised', label: '人工已修订' }] : []),
    { status: item.confirmation, label: item.confirmation === 'confirmed' ? '✓ 已确认' : '待审核' },
  ]
}

/** 已排序的时间轴。二分查找最后一个起点，用前缀最大终点跳过已结束的区间，允许重叠和空档。 */
export function indexTimeline(rows: Entry[]) {
  let max = 0
  const ends = rows.map(row => (max = Math.max(row.end_seconds, max)))
  return (time: number): number[] => {
    let lo = 0, hi = rows.length
    while (lo < hi) {
      const mid = Math.floor((lo + hi) / 2)
      if (rows[mid].start_seconds <= time) lo = mid + 1
      else hi = mid
    }
    const active = []
    for (let i = lo - 1; i >= 0 && ends[i] > time; i--) {
      if (rows[i].end_seconds > time) active.push(i)
    }
    return active.reverse()
  }
}

export function draftOf(item: Entry) {
  return {
    text: 'text' in item ? item.text : '',
    title: 'title' in item ? item.title : '',
    summary: 'summary' in item ? item.summary : '',
    start: String(item.start_seconds), end: String(item.end_seconds),
  }
}
export type Draft = ReturnType<typeof draftOf>

export function validateDraft(item: Entry, draft: Draft, duration: number): string {
  if ('text' in item) {
    if (!draft.text.trim() || draft.text.includes('\0')) return '请填写有效的字幕文本。'
  } else {
    if (!draft.title.trim() || [...draft.title.trim()].length > 200 || draft.title.includes('\0'))
      return '章节标题须为 1 至 200 字。'
    if (!draft.summary.trim() || [...draft.summary.trim()].length > 2000 || draft.summary.includes('\0'))
      return '章节摘要须为 1 至 2000 字。'
  }
  const start = Number(draft.start), end = Number(draft.end)
  if (!draft.start.trim() || !draft.end.trim() || !Number.isFinite(start) || !Number.isFinite(end))
    return '请填写完整的起止时间。'
  if (start < 0 || start >= end) return '开始时间须非负，且早于结束时间。'
  if (end > duration) return `结束时间超过视频时长（${duration} 秒）。`
  return ''
}

export function changes(item: Entry, draft: Draft, published: boolean) {
  const body: SubtitleEdit & ChapterEdit = { expected_version: item.version }
  if (Number(draft.start) !== item.start_seconds || Number(draft.end) !== item.end_seconds) {
    body.start_seconds = Number(draft.start)
    body.end_seconds = Number(draft.end)
  }
  if ('text' in item) {
    if (draft.text.trim() !== item.text) body.text = draft.text.trim()
  } else {
    if (draft.title.trim() !== item.title) body.title = draft.title.trim()
    if (draft.summary.trim() !== item.summary) body.summary = draft.summary.trim()
  }
  if (Object.keys(body).length === 1) return null
  if (published) body.acknowledge_access_suspension = true
  return body
}

export function canSeek(start: number, duration: number) {
  return Number.isFinite(start) && Number.isFinite(duration) && start >= 0 && start < duration
}

export function shortcutAllowed(event: KeyboardEvent) {
  return event.code === 'Space' && !event.repeat && !event.isComposing && !event.defaultPrevented &&
    !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey &&
    !(event.target as HTMLElement | null)?.closest('input,textarea,button,a,select,video,summary,[contenteditable],[role="button"]')
}
