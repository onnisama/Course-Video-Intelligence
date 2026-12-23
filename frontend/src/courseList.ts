import { computed, ref, watch, type Ref } from 'vue'

import type { Course, CourseListItem, CourseRole, UserIdentity } from './api'

export type CourseRefreshReason = 'create' | 'rename'

export interface CourseRefreshContext {
  reason: CourseRefreshReason
  courseId: string
}

const DEFAULT_LOAD_ERROR = '暂时无法加载课程列表，请稍后重试。'
const DEFAULT_REFRESH_ERROR = '暂时无法同步最新课程列表，请稍后重试。'

export function formatCourseRefreshError(
  context: CourseRefreshContext | null,
  activeCourseId: string | null = null,
): string {
  if (context === null) return DEFAULT_LOAD_ERROR
  const matchesScope = activeCourseId === null || activeCourseId === context.courseId
  if (!matchesScope) return DEFAULT_REFRESH_ERROR
  if (context.reason === 'create') return '课程已创建，但暂时无法同步最新课程列表，请稍后重试。'
  return '课程名称已保存，但暂时无法同步最新课程列表，请稍后重试。'
}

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
  const hasLoaded = ref(false)
  const coursesLoading = ref(false)
  const coursesRefreshing = ref(false)
  const coursesError = ref('')
  const hasRefreshError = ref(false)
  const refreshContext = ref<CourseRefreshContext | null>(null)
  const coursesRefreshError = computed(() =>
    hasRefreshError.value ? formatCourseRefreshError(refreshContext.value, null) : '',
  )
  let requestId = 0

  function refreshErrorForCourse(courseId: string | null): string {
    return hasRefreshError.value ? formatCourseRefreshError(refreshContext.value, courseId) : ''
  }

  function invalidatePendingRequests(): void {
    requestId++
    coursesLoading.value = false
    coursesRefreshing.value = false
  }

  async function loadCourses(): Promise<boolean> {
    if (!isCurrentSession()) return false
    const currentRequest = ++requestId
    refreshContext.value = null
    hasRefreshError.value = false
    coursesLoading.value = true
    coursesRefreshing.value = false
    coursesError.value = ''
    try {
      const result = await fetchCourses()
      if (currentRequest !== requestId || !isCurrentSession()) return false
      courses.value = result
      hasLoaded.value = true
      return true
    } catch (failure) {
      if (currentRequest === requestId && isCurrentSession()) {
        if (handleSessionError?.(failure)) return false
        coursesError.value = DEFAULT_LOAD_ERROR
      }
      return false
    } finally {
      if (currentRequest === requestId) coursesLoading.value = false
    }
  }

  async function refreshCourses(context?: CourseRefreshContext): Promise<boolean> {
    if (!isCurrentSession()) return false
    const currentRequest = ++requestId
    if (context !== undefined) refreshContext.value = context
    coursesLoading.value = false
    coursesRefreshing.value = true
    try {
      const result = await fetchCourses()
      if (currentRequest !== requestId || !isCurrentSession()) return false
      courses.value = result
      hasLoaded.value = true
      hasRefreshError.value = false
      refreshContext.value = null
      coursesError.value = ''
      return true
    } catch (failure) {
      if (currentRequest === requestId && isCurrentSession()) {
        if (handleSessionError?.(failure)) return false
        if (hasLoaded.value || courses.value.length > 0) {
          coursesError.value = ''
          hasRefreshError.value = true
        } else {
          hasRefreshError.value = false
          coursesError.value = formatCourseRefreshError(refreshContext.value, null)
        }
      }
      return false
    } finally {
      if (currentRequest === requestId) coursesRefreshing.value = false
    }
  }

  function upsertCreatedCourse(course: Course): void {
    // Invalidate any in-flight list fetch so a stale response cannot drop the newly created course.
    invalidatePendingRequests()
    const createdItem: CourseListItem = { ...course, role: 'teacher' }
    const existingIndex = courses.value.findIndex(item => item.id === course.id)
    if (existingIndex !== -1) {
      const next = [...courses.value]
      next[existingIndex] = createdItem
      courses.value = next
      return
    }
    courses.value = [createdItem, ...courses.value]
  }

  function applyRenamedCourse(course: Course): void {
    // Invalidate any in-flight list fetch so a stale response cannot revert the renamed title.
    invalidatePendingRequests()
    const existingIndex = courses.value.findIndex(item => item.id === course.id)
    if (existingIndex === -1) return
    const current = courses.value[existingIndex]
    const next = [...courses.value]
    next[existingIndex] = {
      ...current,
      title: course.title,
      updatedAt: course.updatedAt || current.updatedAt,
    }
    courses.value = next
  }

  function resetCourses(): void {
    invalidatePendingRequests()
    refreshContext.value = null
    hasRefreshError.value = false
    courses.value = []
    hasLoaded.value = false
    coursesError.value = ''
  }

  return {
    courses,
    hasLoaded,
    coursesLoading,
    coursesRefreshing,
    coursesError,
    coursesRefreshError,
    refreshErrorForCourse,
    loadCourses,
    refreshCourses,
    upsertCreatedCourse,
    applyRenamedCourse,
    resetCourses,
  }
}

export function useCourseTitleDraft(selectedCourse: Ref<CourseListItem | undefined>) {
  const editingTitle = ref('')
  const syncedTitle = ref('')
  const titleChangedNotice = ref('')
  let activeCourseId: string | null = null

  function resetDraft(): void {
    activeCourseId = null
    editingTitle.value = ''
    syncedTitle.value = ''
    titleChangedNotice.value = ''
  }

  function openDraft(course: CourseListItem): void {
    activeCourseId = course.id
    editingTitle.value = course.title
    syncedTitle.value = course.title
    titleChangedNotice.value = ''
  }

  function applySavedTitle(courseId: string, title: string): void {
    if (activeCourseId !== courseId) return
    syncedTitle.value = title
    editingTitle.value = title
    titleChangedNotice.value = ''
  }

  function adoptLatestTitle(): void {
    editingTitle.value = syncedTitle.value
    titleChangedNotice.value = ''
  }

  function syncFromCourse(course: CourseListItem | undefined): void {
    if (!course) {
      resetDraft()
      return
    }
    if (course.id !== activeCourseId) {
      openDraft(course)
      return
    }
    if (course.title === syncedTitle.value) return

    const hasUnsavedEdit = editingTitle.value !== syncedTitle.value
    syncedTitle.value = course.title
    if (!hasUnsavedEdit || editingTitle.value === course.title) {
      editingTitle.value = course.title
      titleChangedNotice.value = ''
      return
    }
    titleChangedNotice.value = `课程名称已更新为「${course.title}」，当前保留了未保存输入，请核对后再保存。`
  }

  watch(
    () => selectedCourse.value,
    (course) => {
      syncFromCourse(course)
    },
    { flush: 'sync' },
  )

  return {
    editingTitle,
    syncedTitle,
    titleChangedNotice,
    openDraft,
    resetDraft,
    applySavedTitle,
    adoptLatestTitle,
  }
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
