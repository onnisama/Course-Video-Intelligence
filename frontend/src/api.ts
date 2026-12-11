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

export type VideoStatus = 'draft' | 'pending_review' | 'published'

export interface CourseVideo {
  id: string
  courseId: string
  title: string
  originalFilename: string
  uploadedAt: string
  status: VideoStatus
}

export class ApiError extends Error {
  readonly status: number
  readonly detail: Readonly<Record<string, unknown>>

  constructor(status: number, detail: Readonly<Record<string, unknown>> = {}) {
    super(`HTTP ${status}`)
    this.status = status
    this.detail = detail
  }
}

async function request(path: string, options?: RequestInit): Promise<Response> {
  const response = await fetch(`/api${path}`, options)
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null)
    let detail: Record<string, unknown> = {}
    if (typeof payload === 'object' && payload !== null && 'detail' in payload) {
      const value = payload.detail
      if (typeof value === 'object' && value !== null && !Array.isArray(value)) {
        detail = value as Record<string, unknown>
      }
    }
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
  return payload.items.map((item: unknown) => ({ ...readCourse(item), role: readCourseRole((item as { role?: unknown }).role) }))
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

export interface VideoUploadAttempt {
  readonly file: File
  readonly title: string
  readonly idempotencyKey: string
}

export function prepareVideoUpload(
  file: File, title: string, previous?: VideoUploadAttempt,
): VideoUploadAttempt {
  const normalizedTitle = title.trim()
  if (previous?.file === file && previous.title === normalizedTitle) return previous

  const bytes = crypto.getRandomValues(new Uint8Array(16))
  const idempotencyKey = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  return { file, title: normalizedTitle, idempotencyKey }
}

export async function uploadCourseVideo(
  courseId: string, file: File, title: string, signal?: AbortSignal, idempotencyKey?: string,
): Promise<CourseVideo> {
  const body = new FormData()
  body.append('file', file)
  const normalizedTitle = title.trim()
  if (normalizedTitle) body.append('title', normalizedTitle)
  const response = await request(`/courses/${encodeURIComponent(courseId)}/videos`, {
    method: 'POST', body, signal,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })
  return readVideo(await response.json())
}

export async function checkHealth(): Promise<void> {
  const data: unknown = await (await request('/health')).json()
  if (typeof data !== 'object' || data === null || !('status' in data) || data.status !== 'ok') {
    throw new Error('服务状态响应不符合约定')
  }
}
