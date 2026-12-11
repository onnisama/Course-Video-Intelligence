import { ref } from 'vue'

import type { CourseMember } from './api'

export function useCourseMemberList(
  fetchMembers: (courseId: string) => Promise<CourseMember[]>,
  formatError: (failure: unknown) => string,
) {
  const members = ref<CourseMember[]>([])
  const loading = ref(false)
  const hasLoaded = ref(false)
  const loadError = ref('')
  const refreshError = ref('')
  let listRequestVersion = 0

  async function loadMembers(courseId: string): Promise<boolean> {
    const version = ++listRequestVersion
    loading.value = true
    loadError.value = ''
    refreshError.value = ''

    try {
      const items = await fetchMembers(courseId)
      if (version !== listRequestVersion) return false
      members.value = items
      hasLoaded.value = true
      return true
    } catch (failure) {
      if (version !== listRequestVersion) return false
      members.value = []
      hasLoaded.value = false
      loadError.value = formatError(failure)
      return false
    } finally {
      if (version === listRequestVersion) loading.value = false
    }
  }

  async function refreshMembers(courseId: string): Promise<boolean> {
    const version = ++listRequestVersion
    refreshError.value = ''

    try {
      const items = await fetchMembers(courseId)
      if (version !== listRequestVersion) return false
      members.value = items
      hasLoaded.value = true
      return true
    } catch (failure) {
      if (version !== listRequestVersion) return false
      refreshError.value = formatError(failure)
      return false
    } finally {
      if (version === listRequestVersion) loading.value = false
    }
  }

  function resetMembers(): void {
    listRequestVersion += 1
    members.value = []
    loading.value = false
    hasLoaded.value = false
    loadError.value = ''
    refreshError.value = ''
  }

  return {
    members,
    loading,
    hasLoaded,
    loadError,
    refreshError,
    loadMembers,
    refreshMembers,
    resetMembers,
  }
}
