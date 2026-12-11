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

export class ApiError extends Error {
  constructor(public readonly status: number, public readonly code?: string) {
    super(`HTTP ${status}`)
    this.name = 'ApiError'
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

async function readErrorCode(response: Response): Promise<string | undefined> {
  try {
    const payload: unknown = await response.json()
    if (!isRecord(payload) || !isRecord(payload.detail)) return undefined
    return typeof payload.detail.code === 'string' ? payload.detail.code : undefined
  } catch {
    return undefined
  }
}

async function request(path: string, options?: RequestInit): Promise<Response> {
  const response = await fetch(`/api${path}`, options)
  if (!response.ok) throw new ApiError(response.status, await readErrorCode(response))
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

export async function checkHealth(): Promise<void> {
  const data: unknown = await (await request('/health')).json()
  if (typeof data !== 'object' || data === null || !('status' in data) || data.status !== 'ok') {
    throw new Error('服务状态响应不符合约定')
  }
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
