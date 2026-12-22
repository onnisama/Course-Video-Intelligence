import { computed, ref, type Ref } from 'vue'

import type { CourseListItem, CourseRole, UserIdentity } from './api'

const ROLE_LABELS: Record<CourseRole, string> = { teacher: '教师', ta: '助教', student: '学生' }

export function roleLabel(role: CourseRole): string {
  return ROLE_LABELS[role]
}

export function canUseCourseWorkspace(course: CourseListItem | undefined): course is CourseListItem {
  return course?.role === 'teacher' || course?.role === 'ta'
}

export function useCourseList(
  fetchCourses: () => Promise<CourseListItem[]>,
  isCurrentSession: () => boolean = () => true,
  handleSessionError?: (failure: unknown) => boolean,
) {
  const courses = ref<CourseListItem[]>([])
  const coursesLoading = ref(false)
  const coursesError = ref('')
  let requestId = 0

  async function loadCourses(): Promise<boolean> {
    if (!isCurrentSession()) return false
    const currentRequest = ++requestId
    coursesLoading.value = true
    coursesError.value = ''
    try {
      const result = await fetchCourses()
      if (currentRequest !== requestId || !isCurrentSession()) return false
      courses.value = result
      return true
    } catch (failure) {
      if (currentRequest === requestId && isCurrentSession()) {
        if (handleSessionError?.(failure)) return false
        coursesError.value = '暂时无法加载课程列表，请稍后重试。'
      }
      return false
    } finally {
      if (currentRequest === requestId) coursesLoading.value = false
    }
  }

  function resetCourses(): void {
    requestId++
    courses.value = []
    coursesError.value = ''
    coursesLoading.value = false
  }

  return { courses, coursesLoading, coursesError, loadCourses, resetCourses }
}

export function useSelectedCourse(
  courses: Ref<CourseListItem[]>,
  loadCourses: () => Promise<boolean>,
  onAccessLost?: () => void,
) {
  const selectedCourseId = ref<string | null>(null)
  const selectedCourse = computed(() => {
    const course = courses.value.find(course => course.id === selectedCourseId.value)
    return canUseCourseWorkspace(course) ? course : undefined
  })

  function openCourse(course: CourseListItem): void {
    selectedCourseId.value = course.id
  }

  function closeCourse(): void {
    selectedCourseId.value = null
  }

  async function refreshAfterAccessDenied(courseId: string): Promise<void> {
    const loaded = await loadCourses()
    if (!loaded) return
    const course = courses.value.find(course => course.id === courseId)
    if (!canUseCourseWorkspace(course) && selectedCourseId.value === courseId) {
      selectedCourseId.value = null
      onAccessLost?.()
    }
  }

  return { selectedCourseId, selectedCourse, openCourse, closeCourse, refreshAfterAccessDenied }
}

export type CourseAccessRecoveryResult = 'same-user' | 'switched' | 'expired' | 'unavailable' | 'stale'

export interface CourseAccessRecoveryOptions {
  courseId: string
  currentUserId: string | null
  isCurrentSession: () => boolean
  readCurrentUser: () => Promise<UserIdentity | null>
  refreshRole: (courseId: string) => Promise<void>
  switchIdentity: (identity: UserIdentity) => void | Promise<void>
  sessionExpired: () => void | Promise<void>
}

export async function recoverCourseAccess({
  courseId, currentUserId, isCurrentSession, readCurrentUser, refreshRole, switchIdentity, sessionExpired,
}: CourseAccessRecoveryOptions): Promise<CourseAccessRecoveryResult> {
  if (!isCurrentSession()) return 'stale'
  let identity: UserIdentity | null
  try {
    identity = await readCurrentUser()
  } catch {
    return isCurrentSession() ? 'unavailable' : 'stale'
  }
  if (!isCurrentSession()) return 'stale'
  if (identity === null) {
    await sessionExpired()
    return 'expired'
  }
  if (currentUserId === null || identity.id !== currentUserId) {
    await switchIdentity(identity)
    return 'switched'
  }
  await refreshRole(courseId)
  return 'same-user'
}

// Preserve server order except for the course just created in this session.
export function newestFirst(items: CourseListItem[], createdId: string | null): CourseListItem[] {
  const index = items.findIndex(item => item.id === createdId)
  if (index <= 0) return items
  return [items[index], ...items.slice(0, index), ...items.slice(index + 1)]
}

export function courseDate(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleDateString('zh-CN', {
    year: 'numeric', month: 'long', day: 'numeric',
  })
}

// Local Pexels photos, see assets/courses/README.md. Roles do not determine the course subject.
export function coursePhoto(title: string): number {
  if (/硬件|体系结构|智能计算|计算机组成|嵌入式|电路|微机/.test(title)) return 2582937
  if (/操作系统|计算机网络|数据库|系统管理/.test(title)) return 1181675
  if (/软件|编程|程序设计|算法|数据结构|python|java|c\+\+/i.test(title)) return 546819
  const studyPhotos = [4145190, 256541, 207662]
  const index = Array.from(title).reduce((sum, char) => sum + char.charCodeAt(0), 0)
  return studyPhotos[index % studyPhotos.length]
}
