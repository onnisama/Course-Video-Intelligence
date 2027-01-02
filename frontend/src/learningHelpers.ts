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

function computeGenericAngleIndices(line: string): Set<number> {
  const inside = new Set<number>()
  for (let i = 0; i < line.length; i += 1) {
    if (line[i] !== '<') continue
    const prev = line[i - 1] ?? ''
    if (!/[A-Za-z0-9_>]/.test(prev)) continue
    let depth = 1
    let j = i + 1
    while (j < line.length && depth > 0) {
      const ch = line[j]
      if (ch === '<') depth += 1
      else if (ch === '>') depth -= 1
      else if (!/[A-Za-z0-9_,\s*&:[\]]/.test(ch)) break
      j += 1
    }
    if (depth === 0) {
      for (let k = i + 1; k < j - 1; k += 1) inside.add(k)
    }
  }
  return inside
}

function isNonTernaryQuestion(line: string, i: number): boolean {
  const prev = line[i - 1] ?? ''
  const next = line[i + 1] ?? ''
  return next === '.' || next === '?' || prev === '?' || next === ':'
}

function isNonTernaryColon(line: string, i: number): boolean {
  const prev = line[i - 1] ?? ''
  const next = line[i + 1] ?? ''
  return (
    prev === ':' ||
    next === ':' ||
    prev === '?' ||
    line.slice(i + 1, i + 3) === '//' ||
    next === '='
  )
}

function isDotPreserved(line: string, i: number): boolean {
  const prev = line[i - 1] ?? ''
  const next = line[i + 1] ?? ''
  return (
    /\d/.test(next) ||
    (prev === '?' && /[\p{L}\p{N}_[(]/u.test(next)) ||
    (/[\p{L}\p{N}]/u.test(prev) && /[\p{L}\p{N}]/u.test(next))
  )
}

function formatCaptionLine(source: string): string {
  const line = source
    .replace(/[“”‘’「」『』《》〈〉【】"]/g, '')
    .replace(/[，。、；：！？…—～]+/g, ' ')

  const len = line.length
  const parenDepth = new Int32Array(len)
  const bracketDepth = new Int32Array(len)
  let pDepth = 0
  let bDepth = 0
  for (let i = 0; i < len; i += 1) {
    const ch = line[i]
    if (ch === '(') {
      parenDepth[i] = pDepth
      pDepth += 1
    } else if (ch === ')') {
      pDepth = Math.max(0, pDepth - 1)
      parenDepth[i] = pDepth
    } else {
      parenDepth[i] = pDepth
    }
    if (ch === '[') {
      bracketDepth[i] = bDepth
      bDepth += 1
    } else if (ch === ']') {
      bDepth = Math.max(0, bDepth - 1)
      bracketDepth[i] = bDepth
    } else {
      bracketDepth[i] = bDepth
    }
  }

  const genericInside = computeGenericAngleIndices(line)
  const ternaryQuestions = new Set<number>()
  const ternaryColons = new Set<number>()

  for (let i = 0; i < len; i += 1) {
    if (line[i] !== '?') continue
    if (isNonTernaryQuestion(line, i)) continue
    const before = line.slice(0, i).trim()
    if (!before || !/[A-Za-z0-9_)\]]/.test(before[before.length - 1])) continue
    const baseParen = parenDepth[i]
    const baseBracket = bracketDepth[i]
    let nested = 0
    for (let j = i + 1; j < len; j += 1) {
      if (parenDepth[j] < baseParen || bracketDepth[j] < baseBracket) break
      if (parenDepth[j] > baseParen || bracketDepth[j] > baseBracket) continue
      const ch = line[j]
      if (ch === '?') {
        if (!isNonTernaryQuestion(line, j)) nested += 1
      } else if (ch === ';') {
        if (baseParen === 0) break
      } else if (ch === '.') {
        if (line[j - 1] !== '.' && line[j + 1] !== '.' && !isDotPreserved(line, j)) break
      } else if (ch === ':') {
        if (isNonTernaryColon(line, j)) continue
        if (nested > 0) {
          nested -= 1
        } else if (line.slice(i + 1, j).trim().length > 0 && line.slice(j + 1).trim().length > 0) {
          ternaryQuestions.add(i)
          ternaryColons.add(j)
          break
        }
      }
    }
  }

  let out = ''
  let i = 0
  let inSingleQuote = false
  while (i < len) {
    const ch = line[i]
    const prev = line[i - 1] ?? ''
    const prev2 = line[i - 2] ?? ''
    const next = line[i + 1] ?? ''

    if (ch === '.') {
      let end = i + 1
      while (end < len && line[end] === '.') end += 1
      const count = end - i
      if (count >= 2) {
        const after = line[end] ?? ''
        if (count === 3 && /[A-Za-z_]/.test(after)) {
          out += '...'
        } else {
          out += ' '
        }
        i = end
        continue
      }
      out += isDotPreserved(line, i) ? '.' : ' '
      i += 1
      continue
    }

    if (ch === '!') {
      const nextNonSpace = line.slice(i + 1).trimStart()[0] ?? ''
      const spacedLogicalNot =
        (!prev || !/[\p{L}\p{N}]/u.test(prev)) && /[A-Za-z0-9_(!]/.test(nextNonSpace)
      const keep =
        next === '=' ||
        prev === '!' ||
        next === '!' ||
        /[A-Za-z0-9_(]/.test(next) ||
        spacedLogicalNot ||
        /[\d)]/.test(prev) ||
        (/[A-Za-z]/.test(prev) && !/[A-Za-z]/.test(prev2))
      out += keep ? '!' : ' '
      i += 1
      continue
    }

    if (ch === '?') {
      const keep = isNonTernaryQuestion(line, i) || ternaryQuestions.has(i)
      out += keep ? '?' : ' '
      i += 1
      continue
    }

    if (ch === ':') {
      const keep =
        isNonTernaryColon(line, i) ||
        bracketDepth[i] > 0 ||
        parenDepth[i] > 0 ||
        (/\d/.test(prev) && /\d/.test(next)) ||
        ternaryColons.has(i)
      out += keep ? ':' : ' '
      i += 1
      continue
    }

    if (ch === ';') {
      out += parenDepth[i] > 0 ? ';' : ' '
      i += 1
      continue
    }

    if (ch === ',') {
      const tail = line.slice(i + 1)
      const isThousands = /\d/.test(prev) && /^\d{3}(?!\d)/.test(tail)
      const inCodeGroup = parenDepth[i] > 0 || bracketDepth[i] > 0 || genericInside.has(i)
      out += isThousands || inCodeGroup ? ',' : ' '
      i += 1
      continue
    }

    if (ch === '\'') {
      let end = i + 1
      while (end < len && line[end] === '\'') end += 1
      const count = end - i
      const beforeChar = line[i - 1] ?? ''
      const beforeChar2 = line[i - 2] ?? ''
      const afterChar = line[end] ?? ''
      const isContraction = count === 1 && /[A-Za-z]/.test(beforeChar) && /[A-Za-z]/.test(afterChar)
      if (isContraction) {
        out += '\''
        i = end
        continue
      }
      const isOpenQuote =
        count === 1 && !/[A-Za-z0-9)]/.test(beforeChar) && /[A-Za-z0-9]/.test(afterChar)
      if (isOpenQuote && !inSingleQuote) {
        const closingIdx = line.indexOf('\'', end)
        if (closingIdx > end) {
          inSingleQuote = true
          i = end
          continue
        }
      }
      const isCloseQuote =
        inSingleQuote && count === 1 && /[A-Za-z0-9]/.test(beforeChar) && !/[A-Za-z0-9]/.test(afterChar)
      if (isCloseQuote) {
        inSingleQuote = false
        i = end
        continue
      }
      const isMathPrime =
        /[A-Za-z)]/.test(beforeChar) &&
        (afterChar === '(' || count >= 2 || beforeChar === ')' || !/[A-Za-z]/.test(beforeChar2) || !inSingleQuote)
      if (isMathPrime) {
        out += line.slice(i, end)
      }
      i = end
      continue
    }

    out += ch
    i += 1
  }

  return out.replace(/[ \t\u00A0\u3000]+/g, ' ').trim()
}

export function formatCaptionDisplayText(raw: string): string {
  if (!raw) return ''
  return raw
    .split(/\r?\n/)
    .map(formatCaptionLine)
    .filter(Boolean)
    .join('\n')
}

export function escapeWebVttText(text: string): string {
  return text
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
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
    const formatted = formatCaptionDisplayText(segment.text)
    if (!formatted) continue
    blocks.push(
      `${formatVttTimestamp(segment.start_seconds)} --> ${formatVttTimestamp(segment.end_seconds)}\n${escapeWebVttText(formatted)}`,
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

function isCaptionTrack(track: CaptionTrackLike | undefined): track is CaptionTrackLike {
  return Boolean(track && (track.kind === 'subtitles' || track.kind === 'captions' || !track.kind))
}

export function resolveNativeTrackMode(options: {
  ccEnabled: boolean
  isFullscreen: boolean
  isPictureInPicture: boolean
  preferNativeTrack?: boolean
}): NativeTrackMode {
  return options.ccEnabled &&
    (options.isFullscreen || options.isPictureInPicture || Boolean(options.preferNativeTrack))
    ? 'showing'
    : 'hidden'
}

export function hasShowingCaptionTrack(videoEl: CaptionVideoLike | null | undefined): boolean {
  const tracks = videoEl?.textTracks
  if (!tracks) return false
  for (let i = 0; i < tracks.length; i += 1) {
    const track = tracks[i]
    if (isCaptionTrack(track) && track.mode === 'showing') return true
  }
  return false
}

export function reconcileNativeTrackChange(state: {
  ccEnabled: boolean
  isFullscreen: boolean
  isPictureInPicture: boolean
  preferNativeTrack: boolean
  wasNativeShowing: boolean
  nowShowing: boolean
}): {
  ccEnabled: boolean
  preferNativeTrack: boolean
  wasNativeShowing: boolean
  nativeCaptionActive: boolean
} {
  if (state.nowShowing) {
    return {
      ccEnabled: true,
      preferNativeTrack: (!state.isFullscreen && !state.isPictureInPicture) ? true : state.preferNativeTrack,
      wasNativeShowing: true,
      nativeCaptionActive: true,
    }
  }
  return {
    ccEnabled: state.wasNativeShowing ? false : state.ccEnabled,
    preferNativeTrack: false,
    wasNativeShowing: false,
    nativeCaptionActive: state.isFullscreen || state.isPictureInPicture,
  }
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
    if (isCaptionTrack(track) && track.mode !== mode) {
      track.mode = mode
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
