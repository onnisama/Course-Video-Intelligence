export interface StorageLike {
  getItem: (key: string) => string | null
  setItem: (key: string, value: string) => void
  removeItem: (key: string) => void
}

export const PLAYBACK_RATES = [0.75, 1, 1.25, 1.5, 2] as const
export type PlaybackRate = typeof PLAYBACK_RATES[number]

const PLAYBACK_TIME_PREFIX = 'coursemind:pos:v2:'
const LAST_VIDEO_PREFIX = 'coursemind:last-video:v2:'
const PLAYBACK_RATE_KEY = 'coursemind:rate:v1'
const CC_ENABLED_KEY = 'coursemind:cc:v1'

export function isSupportedMp4File(file: { name: string; type?: string }): boolean {
  const lower = file.name.trim().toLowerCase()
  if (lower.endsWith('.mp4')) return true
  return Boolean(lower) && !lower.includes('.') && file.type === 'video/mp4'
}

export interface BatchMemberRoleChange {
  username: string
  fromRole: 'ta' | 'student'
  toRole: 'ta' | 'student'
}

export interface BatchGrantAnalysis {
  roleChanges: BatchMemberRoleChange[]
  protectedTeachers: string[]
}

export function analyzeBatchMemberGrants(
  usernames: readonly string[],
  existingMembers: readonly { username: string; role: 'teacher' | 'ta' | 'student' }[],
  targetRole: 'ta' | 'student',
): BatchGrantAnalysis {
  const byName = new Map<string, { username: string; role: 'teacher' | 'ta' | 'student' }>()
  for (const member of existingMembers) {
    byName.set(member.username.toLowerCase(), member)
  }
  const roleChanges: BatchMemberRoleChange[] = []
  const protectedTeachers: string[] = []
  for (const username of usernames) {
    const existing = byName.get(username.toLowerCase())
    if (!existing) continue
    if (existing.role === 'teacher') {
      protectedTeachers.push(existing.username)
    } else if (existing.role !== targetRole) {
      roleChanges.push({
        username: existing.username,
        fromRole: existing.role,
        toRole: targetRole,
      })
    }
  }
  return { roleChanges, protectedTeachers }
}

export function suggestVideoTitle(filename: string): string {
  const trimmed = filename.trim()
  if (!trimmed) return ''
  const stripped = trimmed.replace(/\.mp4$/i, '').trim()
  return stripped || trimmed
}

export function parseBatchUsernames(raw: string): string[] {
  const seen = new Set<string>()
  const result: string[] = []
  for (const part of raw.split(/[\r\n,，、;；\s]+/)) {
    const cleaned = part.trim()
    if (!cleaned || seen.has(cleaned)) continue
    seen.add(cleaned)
    result.push(cleaned)
  }
  return result
}

export interface PublishBlockInput {
  locked: boolean
  editing: boolean
  ready: boolean
  unconfirmedSubtitles: number
  unconfirmedChapters: number
}

export function getPublishBlockReason(input: PublishBlockInput): string {
  if (input.editing) return '请先保存或取消当前编辑'
  if (!input.ready) return '字幕与章节尚未就绪'
  const sub = Math.max(0, Math.floor(input.unconfirmedSubtitles))
  const ch = Math.max(0, Math.floor(input.unconfirmedChapters))
  if (sub > 0 && ch > 0) return `尚有 ${sub} 句字幕、${ch} 个章节未确认`
  if (sub > 0) return `尚有 ${sub} 句字幕未确认`
  if (ch > 0) return `尚有 ${ch} 个章节未确认`
  if (input.locked) return '当前有操作进行中或审核稿需刷新'
  return ''
}

export interface FilterableReviewRow {
  confirmation: string
  text?: string
  title?: string
  summary?: string
}

export function filterReviewRows<T extends FilterableReviewRow>(
  rows: readonly T[],
  options: { onlyPending: boolean; query: string },
): T[] {
  const needle = options.query.trim().toLowerCase()
  return rows.filter(row => {
    if (options.onlyPending && row.confirmation !== 'pending') return false
    if (!needle) return true
    const haystack = [row.text, row.title, row.summary]
      .filter((part): part is string => typeof part === 'string')
      .join(' ')
      .toLowerCase()
    return haystack.includes(needle)
  })
}

export function formatVttTimestamp(seconds: number): string {
  const safe = Number.isFinite(seconds) && seconds > 0 ? seconds : 0
  const totalMs = Math.round(safe * 1000)
  const hours = Math.floor(totalMs / 3600000)
  const minutes = Math.floor((totalMs % 3600000) / 60000)
  const secs = Math.floor((totalMs % 60000) / 1000)
  const ms = totalMs % 1000
  return (
    `${String(hours).padStart(2, '0')}:` +
    `${String(minutes).padStart(2, '0')}:` +
    `${String(secs).padStart(2, '0')}.` +
    `${String(ms).padStart(3, '0')}`
  )
}

export interface VttSegmentInput {
  start_seconds: number
  end_seconds: number
  text: string
}

export function formatCaptionDisplayText(raw: string): string {
  if (!raw) return ''
  const lines = raw
    .split(/\r?\n/)
    .map(source => {
      let line = source
        .replace(/[“”‘’「」『』《》〈〉【】"]/g, '')
        .replace(/[，。、；：！？…—～]+/g, ' ')
        .replace(/\.{2,}/g, ' ')
        .replace(/[;?!]+/g, ' ')
        .replace(/,/g, (_match, offset: number, src: string) => {
          const prev = src[offset - 1] ?? ''
          const tail = src.slice(offset + 1)
          return /\d/.test(prev) && /^\d{3}(?!\d)/.test(tail) ? ',' : ' '
        })
        .replace(/\./g, (_match, offset: number, src: string) => {
          const prev = src[offset - 1] ?? ''
          const next = src[offset + 1] ?? ''
          return /[\p{L}\p{N}]/u.test(prev) && /[\p{L}\p{N}]/u.test(next) ? '.' : ' '
        })
        .replace(/:/g, (_match, offset: number, src: string) => {
          const prev = src[offset - 1] ?? ''
          const next = src[offset + 1] ?? ''
          if (prev === ':' || next === ':') return ':'
          if (/\d/.test(prev) && /\d/.test(next)) return ':'
          return ' '
        })
        .replace(/'/g, (_match, offset: number, src: string) => {
          const prev = src[offset - 1] ?? ''
          const next = src[offset + 1] ?? ''
          if (/[A-Za-z]/.test(prev) && (/[A-Za-z]/.test(next) || next === '(')) return '\''
          return ''
        })
      line = line.replace(/[ \t\u00A0\u3000]+/g, ' ').trim()
      return line
    })
    .filter(Boolean)
  return lines.join('\n')
}

export function buildWebVtt(segments: readonly VttSegmentInput[]): string {
  const blocks: string[] = []
  for (const segment of segments) {
    if (
      !Number.isFinite(segment.start_seconds) ||
      !Number.isFinite(segment.end_seconds) ||
      segment.start_seconds < 0 ||
      segment.end_seconds <= segment.start_seconds
    ) {
      continue
    }
    const text = formatCaptionDisplayText(segment.text).replaceAll('-->', '->')
    if (!text) continue
    blocks.push(
      `${formatVttTimestamp(segment.start_seconds)} --> ${formatVttTimestamp(segment.end_seconds)}\n${text}`,
    )
  }
  return blocks.length ? `WEBVTT\n\n${blocks.join('\n\n')}\n` : 'WEBVTT\n'
}

export function findActiveCaptionText(
  segments: readonly VttSegmentInput[],
  currentTime: number | null,
): string {
  if (currentTime === null || !Number.isFinite(currentTime) || !segments.length) return ''
  for (let i = segments.length - 1; i >= 0; i -= 1) {
    const seg = segments[i]
    if (
      Number.isFinite(seg.start_seconds) &&
      Number.isFinite(seg.end_seconds) &&
      seg.start_seconds <= currentTime &&
      currentTime < seg.end_seconds
    ) {
      return formatCaptionDisplayText(seg.text)
    }
  }
  return ''
}

export type NativeTrackMode = 'showing' | 'hidden'

export interface CaptionTrackLike {
  kind?: string
  mode: string
}

export interface CaptionVideoLike {
  textTracks?: ArrayLike<CaptionTrackLike> | null
  webkitDisplayingFullscreen?: boolean
}

export interface CaptionDocumentLike {
  fullscreenElement?: unknown
  webkitFullscreenElement?: unknown
  pictureInPictureElement?: unknown
}

export function resolveNativeTrackMode(options: {
  ccEnabled: boolean
  isFullscreen: boolean
  isPictureInPicture: boolean
}): NativeTrackMode {
  return options.ccEnabled && (options.isFullscreen || options.isPictureInPicture)
    ? 'showing'
    : 'hidden'
}

export function isVideoInFullscreen(
  videoEl: CaptionVideoLike | null | undefined,
  doc?: CaptionDocumentLike | null,
): boolean {
  if (!videoEl) return false
  if (doc && (doc.fullscreenElement === videoEl || doc.webkitFullscreenElement === videoEl)) {
    return true
  }
  return Boolean(videoEl.webkitDisplayingFullscreen)
}

export function isVideoInPictureInPicture(
  videoEl: CaptionVideoLike | null | undefined,
  doc?: CaptionDocumentLike | null,
): boolean {
  if (!videoEl || !doc) return false
  return doc.pictureInPictureElement === videoEl
}

export function syncVideoCaptionTracks(
  videoEl: CaptionVideoLike | null | undefined,
  mode: NativeTrackMode,
): void {
  const tracks = videoEl?.textTracks
  if (!tracks) return
  for (let i = 0; i < tracks.length; i += 1) {
    const track = tracks[i]
    if (!track) continue
    if (track.kind === 'subtitles' || track.kind === 'captions' || !track.kind) {
      if (track.mode !== mode) track.mode = mode
    }
  }
}

export function savePlaybackTime(
  storage: StorageLike | null | undefined,
  userId: string,
  courseId: string,
  videoId: string,
  seconds: number,
  duration?: number | null,
): void {
  if (!storage || !userId || !courseId || !videoId) return
  const key = `${PLAYBACK_TIME_PREFIX}${encodeURIComponent(userId)}:${courseId}:${videoId}`
  try {
    if (
      !Number.isFinite(seconds) ||
      seconds < 3 ||
      (typeof duration === 'number' && Number.isFinite(duration) && duration > 0 && duration - seconds < 5)
    ) {
      storage.removeItem(key)
      return
    }
    storage.setItem(key, String(Math.floor(seconds)))
  } catch {
    // 浏览器禁用存储或空间不足时静默降级
  }
}

export function loadSavedPlaybackTime(
  storage: StorageLike | null | undefined,
  userId: string,
  courseId: string,
  videoId: string,
  duration?: number | null,
): number | null {
  if (!storage || !userId || !courseId || !videoId) return null
  const key = `${PLAYBACK_TIME_PREFIX}${encodeURIComponent(userId)}:${courseId}:${videoId}`
  try {
    const raw = storage.getItem(key)
    if (!raw) return null
    const parsed = Number(raw)
    if (!Number.isFinite(parsed) || parsed < 3) return null
    if (typeof duration === 'number' && Number.isFinite(duration) && duration > 0 && duration - parsed < 5) {
      return null
    }
    return Math.floor(parsed)
  } catch {
    return null
  }
}

export function saveLastSelectedVideoId(
  storage: StorageLike | null | undefined,
  userId: string,
  courseId: string,
  videoId: string,
): void {
  if (!storage || !userId || !courseId || !videoId) return
  try {
    storage.setItem(`${LAST_VIDEO_PREFIX}${encodeURIComponent(userId)}:${courseId}`, videoId)
  } catch {
    // 静默降级
  }
}

export function loadLastSelectedVideoId(
  storage: StorageLike | null | undefined,
  userId: string,
  courseId: string,
): string | null {
  if (!storage || !userId || !courseId) return null
  try {
    const raw = storage.getItem(`${LAST_VIDEO_PREFIX}${encodeURIComponent(userId)}:${courseId}`)
    return raw && raw.trim() ? raw.trim() : null
  } catch {
    return null
  }
}

export function savePlaybackRate(
  storage: StorageLike | null | undefined,
  rate: number,
): void {
  if (!storage) return
  try {
    storage.setItem(PLAYBACK_RATE_KEY, String(rate))
  } catch {
    // 静默降级
  }
}

export function loadPlaybackRate(storage: StorageLike | null | undefined): PlaybackRate {
  if (!storage) return 1
  try {
    const raw = Number(storage.getItem(PLAYBACK_RATE_KEY))
    return (PLAYBACK_RATES as readonly number[]).includes(raw) ? (raw as PlaybackRate) : 1
  } catch {
    return 1
  }
}

export function saveCcEnabled(
  storage: StorageLike | null | undefined,
  enabled: boolean,
): void {
  if (!storage) return
  try {
    storage.setItem(CC_ENABLED_KEY, enabled ? '1' : '0')
  } catch {
    // 静默降级
  }
}

export function loadCcEnabled(storage: StorageLike | null | undefined): boolean {
  if (!storage) return true
  try {
    const raw = storage.getItem(CC_ENABLED_KEY)
    if (raw === null) return true
    return raw === '1'
  } catch {
    return true
  }
}

export function nextPlaybackRate(current: number): PlaybackRate {
  const idx = (PLAYBACK_RATES as readonly number[]).indexOf(current)
  if (idx === -1) return 1
  return PLAYBACK_RATES[(idx + 1) % PLAYBACK_RATES.length]
}

export function formatPlaybackRate(rate: number): string {
  return `${Number.isInteger(rate) ? rate.toFixed(1) : String(rate)}×`
}

export interface AppLocationState {
  studentCourseId: string | null
  manageCourseId: string | null
  reviewVideoId: string | null
}

export function parseAppLocation(search: string): AppLocationState {
  const params = new URLSearchParams(search)
  const studentCourseId = params.get('course')
  const manageCourseId = params.get('manage')
  const reviewVideoId = params.get('review')
  return {
    studentCourseId: studentCourseId !== null ? studentCourseId : null,
    manageCourseId: manageCourseId && manageCourseId.trim() ? manageCourseId.trim() : null,
    reviewVideoId: reviewVideoId && reviewVideoId.trim() ? reviewVideoId.trim() : null,
  }
}
