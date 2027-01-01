export interface UserIdentity {
  id: string
  username: string
}

export type CourseRole = 'teacher' | 'ta' | 'student'

export interface Course {
  id: string
  title: string
  createdAt: string
  updatedAt: string
}

export interface CourseListItem extends Course {
  role: CourseRole
}

export type GrantableCourseRole = 'ta' | 'student'

export interface CourseMember {
  userId: string
  username: string
  role: CourseRole
  createdAt: string
  updatedAt: string
}

export type FeedbackTargetType = 'subtitle_segment' | 'chapter'
export type FeedbackStatus = 'pending' | 'handled'
export type FeedbackStatusFilter = FeedbackStatus | 'all'

export interface CourseFeedbackItem {
  feedbackId: string
  targetType: FeedbackTargetType
  targetId: string
  videoId: string
  videoTitle: string
  targetExcerpt: string
  content: string
  status: FeedbackStatus
  submittedBy: string
  submittedAt: string
  handledBy: string | null
  handledAt: string | null
}

export interface CourseFeedbackList {
  items: CourseFeedbackItem[]
  page: number
  pageSize: number
  total: number
  pendingTotal: number
}

export interface CourseFeedbackQuery {
  status?: FeedbackStatusFilter
  targetType?: FeedbackTargetType | null
  videoId?: string | null
  page?: number
  pageSize?: number
}

export interface SubmitCourseFeedbackInput {
  targetType: FeedbackTargetType
  targetId: string
  content: string
}

export interface CourseFeedbackCreated {
  feedbackId: string
  targetType: FeedbackTargetType
  targetId: string
  content: string
  status: 'pending'
  submittedAt: string
}

export interface CourseFeedbackHandled {
  feedbackId: string
  status: 'handled'
  handledBy: string
  handledAt: string
}

export type VideoStatus = 'draft' | 'pending_review' | 'published'

export interface CourseVideo {
  id: string
  courseId: string
  title: string
  originalFilename: string
  uploadedAt: string
  status: VideoStatus
}

export interface PublishedCourseVideo {
  id: string
  title: string
  durationSeconds: number | null
}

export type ProcessingPurpose = 'subtitle_generation' | 'subtitle_and_chapter_generation'

export type AsrRecipient = 'bailian'
export type LlmRecipient = 'tongji'
export type ProcessingRecipients = { asr: AsrRecipient; llm?: LlmRecipient }

export interface ProcessingAuthorizationInput {
  services: ('asr' | 'llm')[]
  data_categories: ('audio' | 'subtitle_text')[]
  recipients: ProcessingRecipients
  purpose: ProcessingPurpose
  valid_until: string | null
}

export interface ProcessingAuthorization extends Omit<ProcessingAuthorizationInput, 'purpose' | 'recipients'> {
  authorization_id: string
  confirmed_by: string
  confirmed_at: string
  revoked_at: null
  purpose: string
  recipients: Record<string, string> | null
}

export class ApiError extends Error {
  readonly status: number
  readonly detail: Readonly<Record<string, unknown>>

  constructor(status: number, detail: Readonly<Record<string, unknown>> | string = {}) {
    super(`HTTP ${status}`)
    this.name = 'ApiError'
    this.status = status
    this.detail = typeof detail === 'string' ? { code: detail } : detail
  }

  get code(): string | undefined {
    return typeof this.detail.code === 'string' ? this.detail.code : undefined
  }
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export async function request(path: string, options?: RequestInit): Promise<Response> {
  const response = await fetch(`/api${path}`, options)
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null)
    const detail = isRecord(payload) && isRecord(payload.detail) ? payload.detail : {}
    throw new ApiError(response.status, detail)
  }
  return response
}

async function readIdentity(response: Response): Promise<UserIdentity> {
  const payload: unknown = await response.json()
  if (
    typeof payload !== 'object' || payload === null ||
    !('id' in payload) || typeof payload.id !== 'string' ||
    !('username' in payload) || typeof payload.username !== 'string'
  ) throw new Error('无法识别账号响应')
  return { id: payload.id, username: payload.username }
}

function readCourse(payload: unknown): Course {
  if (typeof payload !== 'object' || payload === null) throw new Error('无法识别课程响应')
  const record = payload as Record<string, unknown>
  if (typeof record.id !== 'string' || typeof record.title !== 'string') {
    throw new Error('无法识别课程响应')
  }
  return {
    id: record.id,
    title: record.title,
    createdAt: typeof record.created_at === 'string' ? record.created_at : '',
    updatedAt: typeof record.updated_at === 'string' ? record.updated_at : '',
  }
}

function readCourseRole(value: unknown): CourseRole {
  if (value === 'teacher' || value === 'ta' || value === 'student') return value
  throw new Error('无法识别课程角色')
}

function readCourseListItem(payload: unknown): CourseListItem {
  if (!isRecord(payload)) throw new Error('无法识别课程响应')
  return { ...readCourse(payload), role: readCourseRole(payload.role) }
}

export function isResourceId(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(value)
}

export function studentCoursePath(courseId: string): string {
  if (!isResourceId(courseId)) throw new ApiError(422, 'INVALID_REQUEST')
  return `/courses/${courseId}`
}

export async function login(username: string, password: string): Promise<UserIdentity> {
  return readIdentity(await request('/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  }))
}

export async function currentUser(): Promise<UserIdentity | null> {
  try {
    return await readIdentity(await request('/auth/me'))
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return null
    throw error
  }
}

export async function logout(): Promise<void> {
  await request('/auth/logout', { method: 'POST' })
}

export async function listCourses(): Promise<CourseListItem[]> {
  const payload: unknown = await (await request('/courses')).json()
  if (typeof payload !== 'object' || payload === null || !('items' in payload) || !Array.isArray(payload.items)) {
    throw new Error('无法识别课程列表响应')
  }
  return payload.items.map(readCourseListItem)
}

export async function getCourseDetail(courseId: string, signal?: AbortSignal): Promise<CourseListItem> {
  const response = await request(studentCoursePath(courseId), { cache: 'no-store', signal })
  return readCourseListItem(await response.json())
}

function readPublishedVideo(payload: unknown): PublishedCourseVideo {
  if (!isRecord(payload)) throw new Error('无法识别已发布视频响应')
  const { video_id, title, video_status, duration_seconds } = payload
  if (
    !isResourceId(video_id) || typeof title !== 'string' || video_status !== 'published' ||
    !(duration_seconds === null ||
      (typeof duration_seconds === 'number' && Number.isFinite(duration_seconds) && duration_seconds >= 0))
  ) {
    throw new Error('无法识别已发布视频响应')
  }
  return { id: video_id, title, durationSeconds: duration_seconds }
}

export async function listPublishedVideos(courseId: string, signal?: AbortSignal): Promise<PublishedCourseVideo[]> {
  const response = await request(`${studentCoursePath(courseId)}/published-videos`, { cache: 'no-store', signal })
  const payload: unknown = await response.json()
  if (!isRecord(payload) || !Array.isArray(payload.items)) throw new Error('无法识别已发布视频列表响应')
  return payload.items.map(readPublishedVideo)
}

export function publishedVideoPlaybackUrl(courseId: string, videoId: string): string {
  if (!isResourceId(videoId)) throw new ApiError(422, 'INVALID_REQUEST')
  return `/api${studentCoursePath(courseId)}/videos/${videoId}/playback`
}

export async function createCourse(title: string): Promise<Course> {
  return readCourse(await (await request('/courses', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title }),
  })).json())
}

export async function renameCourse(id: string, title: string): Promise<Course> {
  return readCourse(await (await request(`/courses/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title }),
  })).json())
}

function readVideo(payload: unknown): CourseVideo {
  if (typeof payload !== 'object' || payload === null) throw new Error('无法识别视频响应')
  const record = payload as Record<string, unknown>
  const status = record.video_status
  if (
    typeof record.video_id !== 'string' || typeof record.course_id !== 'string' ||
    typeof record.title !== 'string' || typeof record.original_filename !== 'string' ||
    typeof record.uploaded_at !== 'string' || Number.isNaN(Date.parse(record.uploaded_at)) ||
    (status !== 'draft' && status !== 'pending_review' && status !== 'published')
  ) {
    throw new Error('无法识别视频响应')
  }
  return {
    id: record.video_id,
    courseId: record.course_id,
    title: record.title,
    originalFilename: record.original_filename,
    uploadedAt: record.uploaded_at,
    status,
  }
}

export async function listUploadedVideos(courseId: string, signal?: AbortSignal): Promise<CourseVideo[]> {
  const response = await request(`/courses/${encodeURIComponent(courseId)}/videos`, { signal })
  const payload: unknown = await response.json()
  if (typeof payload !== 'object' || payload === null || !('items' in payload) || !Array.isArray(payload.items)) {
    throw new Error('无法识别视频列表响应')
  }
  return payload.items.map(readVideo)
}

export async function uploadCourseVideo(
  courseId: string,
  file: File,
  title: string,
  signal?: AbortSignal,
  idempotencyKey?: string,
  onProgress?: (loaded: number, total: number) => void,
): Promise<CourseVideo> {
  const body = new FormData()
  body.append('file', file)
  const normalizedTitle = title.trim()
  if (normalizedTitle) body.append('title', normalizedTitle)
  const path = `/api/courses/${encodeURIComponent(courseId)}/videos`

  if (!onProgress || typeof XMLHttpRequest !== 'function') {
    const response = await request(`/courses/${encodeURIComponent(courseId)}/videos`, {
      method: 'POST', body, signal,
      headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
    })
    return readVideo(await response.json())
  }

  return new Promise<CourseVideo>((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    let settled = false
    const cleanup = () => {
      signal?.removeEventListener('abort', handleAbort)
    }
    const fail = (error: unknown) => {
      if (settled) return
      settled = true
      cleanup()
      reject(error)
    }
    const handleAbort = () => {
      xhr.abort()
      fail(new DOMException('The operation was aborted.', 'AbortError'))
    }

    if (signal?.aborted) {
      fail(new DOMException('The operation was aborted.', 'AbortError'))
      return
    }
    signal?.addEventListener('abort', handleAbort, { once: true })

    xhr.open('POST', path, true)
    if (idempotencyKey) xhr.setRequestHeader('Idempotency-Key', idempotencyKey)
    xhr.upload.onprogress = (event) => {
      if (settled) return
      const total = event.lengthComputable && event.total > 0 ? event.total : file.size
      onProgress(event.loaded, total)
    }
    xhr.onerror = () => {
      fail(new TypeError('Failed to fetch'))
    }
    xhr.onabort = () => {
      fail(new DOMException('The operation was aborted.', 'AbortError'))
    }
    xhr.onload = () => {
      if (settled) return
      let payload: unknown = null
      try {
        payload = xhr.responseText ? JSON.parse(xhr.responseText) : null
      } catch {
        payload = null
      }
      if (xhr.status < 200 || xhr.status >= 300) {
        const detail = isRecord(payload) && isRecord(payload.detail) ? payload.detail : {}
        fail(new ApiError(xhr.status, detail))
        return
      }
      try {
        const video = readVideo(payload)
        settled = true
        cleanup()
        resolve(video)
      } catch (error) {
        fail(error)
      }
    }
    xhr.send(body)
  })
}

export async function checkHealth(): Promise<void> {
  const data: unknown = await (await request('/health')).json()
  if (typeof data !== 'object' || data === null || !('status' in data) || data.status !== 'ok') {
    throw new Error('服务状态响应不符合约定')
  }
}

function processingAuthorizationPath(courseId: string, videoId: string): string {
  return `/courses/${encodeURIComponent(courseId)}/videos/${encodeURIComponent(videoId)}/processing-authorization`
}

const pendingAuthorizationWrites = new Map<string, Promise<Response>>()

async function writeProcessingAuthorization(path: string, options: RequestInit): Promise<Response> {
  const previous = pendingAuthorizationWrites.get(path)
  const write = (previous?.catch(() => undefined) ?? Promise.resolve()).then(() => request(path, options))
  pendingAuthorizationWrites.set(path, write)
  try {
    return await write
  } finally {
    if (pendingAuthorizationWrites.get(path) === write) pendingAuthorizationWrites.delete(path)
  }
}

export async function getProcessingAuthorization(
  courseId: string, videoId: string, signal?: AbortSignal,
): Promise<ProcessingAuthorization | null> {
  const path = processingAuthorizationPath(courseId, videoId)
  // A reopened panel must read the result of writes sent before the old panel closed.
  await pendingAuthorizationWrites.get(path)?.catch(() => undefined)
  signal?.throwIfAborted()
  const response = await request(path, { signal })
  const result: ProcessingAuthorization | { authorization: null } = await response.json()
  return 'authorization' in result ? result.authorization : result
}

export async function confirmProcessingAuthorization(
  courseId: string, videoId: string, scope: ProcessingAuthorizationInput, signal?: AbortSignal,
): Promise<ProcessingAuthorization> {
  const response = await writeProcessingAuthorization(processingAuthorizationPath(courseId, videoId), {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(scope), signal,
  })
  return response.json()
}

export async function revokeProcessingAuthorization(
  courseId: string, videoId: string, signal?: AbortSignal,
): Promise<void> {
  await writeProcessingAuthorization(processingAuthorizationPath(courseId, videoId), { method: 'DELETE', signal })
}

function isCourseRole(value: unknown): value is CourseRole {
  return value === 'teacher' || value === 'ta' || value === 'student'
}

function readCourseMember(payload: unknown): CourseMember {
  if (
    !isRecord(payload) ||
    typeof payload.user_id !== 'string' ||
    typeof payload.username !== 'string' ||
    !isCourseRole(payload.role) ||
    typeof payload.created_at !== 'string' ||
    typeof payload.updated_at !== 'string'
  ) throw new Error('无法识别课程成员响应')
  return {
    userId: payload.user_id,
    username: payload.username,
    role: payload.role,
    createdAt: payload.created_at,
    updatedAt: payload.updated_at,
  }
}

function courseMembersPath(courseId: string): string {
  return `/courses/${encodeURIComponent(courseId)}/members`
}

export async function listCourseMembers(courseId: string): Promise<CourseMember[]> {
  const payload: unknown = await (await request(courseMembersPath(courseId))).json()
  if (!isRecord(payload) || !Array.isArray(payload.items)) {
    throw new Error('无法识别课程成员列表响应')
  }
  return payload.items.map(readCourseMember)
}

export async function lookupCourseMemberAccount(courseId: string, username: string): Promise<UserIdentity> {
  const query = new URLSearchParams({ username })
  return readIdentity(await request(`${courseMembersPath(courseId)}/lookup?${query.toString()}`))
}

export interface GrantCourseMemberResult {
  member: CourseMember
  created: boolean
}

export async function grantCourseMember(
  courseId: string,
  userId: string,
  role: GrantableCourseRole,
): Promise<GrantCourseMemberResult> {
  const response = await request(courseMembersPath(courseId), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_id: userId, role }),
  })
  return {
    member: readCourseMember(await response.json()),
    created: response.status === 201,
  }
}

export async function revokeCourseMember(courseId: string, userId: string): Promise<void> {
  await request(`${courseMembersPath(courseId)}/${encodeURIComponent(userId)}`, { method: 'DELETE' })
}

function isFeedbackTargetType(value: unknown): value is FeedbackTargetType {
  return value === 'subtitle_segment' || value === 'chapter'
}

function isFeedbackStatus(value: unknown): value is FeedbackStatus {
  return value === 'pending' || value === 'handled'
}

function isIsoTimestamp(value: unknown): value is string {
  return typeof value === 'string' && !Number.isNaN(Date.parse(value))
}

function isNonNegativeInt(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function courseFeedbackPath(courseId: string): string {
  if (!isResourceId(courseId)) throw new ApiError(422, 'INVALID_REQUEST')
  return `/courses/${courseId}/feedback`
}

function readCourseFeedbackItem(payload: unknown): CourseFeedbackItem {
  if (!isRecord(payload)) throw new Error('无法识别错误反馈响应')
  const {
    feedback_id,
    target_type,
    target_id,
    video_id,
    video_title,
    target_excerpt,
    content,
    status,
    submitted_by,
    submitted_at,
    handled_by,
    handled_at,
  } = payload
  if (
    !isResourceId(feedback_id) ||
    !isFeedbackTargetType(target_type) ||
    !isResourceId(target_id) ||
    !isResourceId(video_id) ||
    typeof video_title !== 'string' ||
    typeof target_excerpt !== 'string' ||
    typeof content !== 'string' ||
    !isFeedbackStatus(status) ||
    typeof submitted_by !== 'string' || !submitted_by ||
    !isIsoTimestamp(submitted_at)
  ) {
    throw new Error('无法识别错误反馈响应')
  }
  const validHandling = status === 'pending'
    ? handled_by === null && handled_at === null
    : typeof handled_by === 'string' && handled_by.length > 0 && isIsoTimestamp(handled_at)
  if (!validHandling) throw new Error('无法识别错误反馈处理状态')
  return {
    feedbackId: feedback_id,
    targetType: target_type,
    targetId: target_id,
    videoId: video_id,
    videoTitle: video_title,
    targetExcerpt: target_excerpt,
    content,
    status,
    submittedBy: submitted_by,
    submittedAt: submitted_at,
    handledBy: handled_by as string | null,
    handledAt: handled_at as string | null,
  }
}

export async function listCourseFeedback(
  courseId: string,
  query: CourseFeedbackQuery = {},
  signal?: AbortSignal,
): Promise<CourseFeedbackList> {
  const params = new URLSearchParams()
  if (query.status) params.set('status', query.status)
  if (query.targetType) params.set('target_type', query.targetType)
  if (query.videoId) {
    if (!isResourceId(query.videoId)) throw new ApiError(422, 'INVALID_REQUEST')
    params.set('video_id', query.videoId)
  }
  if (query.page !== undefined) params.set('page', String(query.page))
  if (query.pageSize !== undefined) params.set('page_size', String(query.pageSize))
  const suffix = params.toString() ? `?${params.toString()}` : ''
  const response = await request(`${courseFeedbackPath(courseId)}${suffix}`, { cache: 'no-store', signal })
  const payload: unknown = await response.json()
  if (
    !isRecord(payload) ||
    !Array.isArray(payload.items) ||
    !isNonNegativeInt(payload.page) || payload.page < 1 ||
    !isNonNegativeInt(payload.page_size) || payload.page_size < 1 ||
    !isNonNegativeInt(payload.total) ||
    !isNonNegativeInt(payload.pending_total)
  ) {
    throw new Error('无法识别错误反馈列表响应')
  }
  return {
    items: payload.items.map(readCourseFeedbackItem),
    page: payload.page,
    pageSize: payload.page_size,
    total: payload.total,
    pendingTotal: payload.pending_total,
  }
}

export async function submitCourseFeedback(
  courseId: string,
  input: SubmitCourseFeedbackInput,
  signal?: AbortSignal,
): Promise<CourseFeedbackCreated> {
  if (!isResourceId(input.targetId)) throw new ApiError(422, 'INVALID_REQUEST')
  const response = await request(courseFeedbackPath(courseId), {
    method: 'POST',
    cache: 'no-store',
    signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      target_type: input.targetType,
      target_id: input.targetId,
      content: input.content,
    }),
  })
  const payload: unknown = await response.json()
  if (
    !isRecord(payload) ||
    !isResourceId(payload.feedback_id) ||
    !isFeedbackTargetType(payload.target_type) ||
    !isResourceId(payload.target_id) ||
    typeof payload.content !== 'string' ||
    payload.status !== 'pending' ||
    !isIsoTimestamp(payload.submitted_at)
  ) {
    throw new Error('无法识别错误反馈提交响应')
  }
  return {
    feedbackId: payload.feedback_id,
    targetType: payload.target_type,
    targetId: payload.target_id,
    content: payload.content,
    status: 'pending',
    submittedAt: payload.submitted_at,
  }
}

export async function handleCourseFeedback(
  courseId: string,
  feedbackId: string,
  signal?: AbortSignal,
): Promise<CourseFeedbackHandled> {
  if (!isResourceId(feedbackId)) throw new ApiError(422, 'INVALID_REQUEST')
  const response = await request(`${courseFeedbackPath(courseId)}/${feedbackId}`, {
    method: 'PATCH',
    cache: 'no-store',
    signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ status: 'handled' }),
  })
  const payload: unknown = await response.json()
  if (
    !isRecord(payload) ||
    !isResourceId(payload.feedback_id) ||
    payload.status !== 'handled' ||
    typeof payload.handled_by !== 'string' || !payload.handled_by ||
    !isIsoTimestamp(payload.handled_at)
  ) {
    throw new Error('无法识别错误反馈处理响应')
  }
  return {
    feedbackId: payload.feedback_id,
    status: 'handled',
    handledBy: payload.handled_by,
    handledAt: payload.handled_at,
  }
}

/** 同源审核与生成请求共用登录会话和错误解析。 */
export function videoTransport(video: Pick<CourseVideo, 'id' | 'courseId'>) {
  if (!isResourceId(video.courseId) || !isResourceId(video.id)) throw new ApiError(422, 'INVALID_REQUEST')
  const base = `/courses/${video.courseId}/videos/${video.id}`
  return {
    preview: `/api${base}/preview`,
    async json<T>(path: string, signal: AbortSignal, method = 'GET', body?: unknown): Promise<T> {
      const response = await request(`${base}/${path}`, {
        method, cache: 'no-store', signal,
        ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
      })
      return response.json()
    },
  }
}
