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
    } catch {
      if (currentRequest === requestId && isCurrentSession()) {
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
