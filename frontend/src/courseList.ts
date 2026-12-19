import { ref } from 'vue'

import type { CourseListItem, CourseRole } from './api'

const ROLE_LABELS: Record<CourseRole, string> = { teacher: '教师', ta: '助教', student: '学生' }

export function roleLabel(role: CourseRole): string {
  return ROLE_LABELS[role]
}

export function useCourseList(fetchCourses: () => Promise<CourseListItem[]>) {
  const courses = ref<CourseListItem[]>([])
  const coursesLoading = ref(false)
  const coursesError = ref('')
  let requestId = 0

  async function loadCourses(): Promise<void> {
    const currentRequest = ++requestId
    coursesLoading.value = true
    coursesError.value = ''
    try {
      const result = await fetchCourses()
      if (currentRequest === requestId) courses.value = result
    } catch {
      if (currentRequest === requestId) {
        coursesError.value = '暂时无法加载课程列表，请稍后重试。'
      }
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
