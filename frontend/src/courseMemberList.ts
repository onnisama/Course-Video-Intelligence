import { ref } from 'vue'

import type {
  CourseMember,
  CourseRole,
  GrantCourseMemberResult,
  GrantableCourseRole,
  UserIdentity,
} from './api'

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

  function removeMember(userId: string): void {
    // Invalidate any in-flight list response so a stale refresh cannot put the
    // member we just removed back into the table.
    listRequestVersion += 1
    members.value = members.value.filter((member) => member.userId !== userId)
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
    removeMember,
    resetMembers,
  }
}

export type CourseMemberErrorContext = 'load' | 'lookup' | 'grant' | 'revoke'

export interface CourseMembersManagerDeps {
  listMembers: (courseId: string) => Promise<CourseMember[]>
  lookupAccount: (courseId: string, username: string) => Promise<UserIdentity>
  grantMember: (
    courseId: string,
    userId: string,
    role: GrantableCourseRole,
  ) => Promise<GrantCourseMemberResult>
  revokeMember: (courseId: string, userId: string) => Promise<void>
  formatError: (failure: unknown, context: CourseMemberErrorContext) => string
  isUserNotFound: (failure: unknown) => boolean
  isMemberNotFound: (failure: unknown) => boolean
  isMemberStaleError: (failure: unknown) => boolean
  roleLabel: (role: CourseRole) => string
}

type PendingCounts = Map<string, number>

function markPending(counts: PendingCounts, userId: string): void {
  counts.set(userId, (counts.get(userId) ?? 0) + 1)
}

function releasePending(counts: PendingCounts, userId: string): void {
  const next = (counts.get(userId) ?? 1) - 1
  if (next > 0) counts.set(userId, next)
  else counts.delete(userId)
}

/**
 * Owns the asynchronous state machine behind CourseMembersPanel.
 *
 * Two monotonic counters keep concurrent responses honest:
 * - `courseSessionVersion` invalidates work started for another course/reset.
 * - `operationVersion` / `latestFeedbackSeq` make sure a slow, older mutation
 *   can never overwrite feedback written by a newer mutation that already
 *   finished (for example a delayed grant 200 arriving after a revoke 204).
 */
export function useCourseMembersManager(deps: CourseMembersManagerDeps) {
  const list = useCourseMemberList(
    deps.listMembers,
    (failure) => deps.formatError(failure, 'load'),
  )
  const {
    members,
    loading,
    hasLoaded,
    loadError,
    refreshError,
    loadMembers,
    refreshMembers,
    removeMember,
    resetMembers,
  } = list

  const activeCourseId = ref('')
  const refreshing = ref(false)
  const actionError = ref('')
  const notice = ref('')
  const lookupLoading = ref(false)
  const grantLoading = ref(false)
  const lookupResult = ref<UserIdentity | null>(null)
  const lookupError = ref('')
  const accountName = ref('')
  const selectedRole = ref<GrantableCourseRole>('student')
  const memberBusyId = ref<string | null>(null)
  const confirmingRevokeId = ref<string | null>(null)

  let courseSessionVersion = 0
  let operationVersion = 0
  let latestFeedbackSeq = 0
  let lookupRequestId = 0
  let grantRequestId = 0
  let rowRequestId = 0

  const pendingUserIds: PendingCounts = new Map()
  const formPendingUserIds: PendingCounts = new Map()

  function clearFeedback(): void {
    actionError.value = ''
    notice.value = ''
    lookupError.value = ''
  }

  function clearLookup(): void {
    lookupResult.value = null
    lookupError.value = ''
  }

  function clearTransientState(): void {
    clearFeedback()
    lookupResult.value = null
    lookupLoading.value = false
    grantLoading.value = false
    memberBusyId.value = null
    confirmingRevokeId.value = null
    refreshError.value = ''
    pendingUserIds.clear()
    formPendingUserIds.clear()
  }

  async function loadCourse(courseId: string = activeCourseId.value): Promise<void> {
    const trimmed = courseId.trim()
    if (!trimmed) {
      loadError.value = '请输入课程 ID。'
      return
    }

    courseSessionVersion += 1
    operationVersion += 1
    latestFeedbackSeq = operationVersion
    lookupRequestId += 1
    grantRequestId += 1
    rowRequestId += 1
    activeCourseId.value = trimmed
    refreshing.value = false
    clearTransientState()

    await loadMembers(trimmed)
  }

  function reset(): void {
    courseSessionVersion += 1
    operationVersion += 1
    latestFeedbackSeq = operationVersion
    lookupRequestId += 1
    grantRequestId += 1
    rowRequestId += 1
    activeCourseId.value = ''
    refreshing.value = false
    resetMembers()
    clearTransientState()
  }

  async function lookupAccount(username: string = accountName.value): Promise<void> {
    const trimmed = username.trim()
    if (!trimmed) {
      lookupError.value = '请输入要查询的账号名。'
      return
    }
    const courseId = activeCourseId.value
    if (!courseId) {
      actionError.value = '请先加载课程。'
      return
    }

    const session = courseSessionVersion
    const opSeq = ++operationVersion
    const requestId = ++lookupRequestId
    lookupLoading.value = true
    clearLookup()
    actionError.value = ''
    refreshError.value = ''
    notice.value = ''

    try {
      const result = await deps.lookupAccount(courseId, trimmed)
      if (session !== courseSessionVersion) return
      if (opSeq < latestFeedbackSeq) return
      latestFeedbackSeq = opSeq
      actionError.value = ''
      lookupResult.value = result
      notice.value = `已找到账号 ${result.username}`
    } catch (failure) {
      if (session !== courseSessionVersion) return
      if (opSeq < latestFeedbackSeq) return
      latestFeedbackSeq = opSeq
      lookupError.value = deps.formatError(failure, 'lookup')
    } finally {
      if (session === courseSessionVersion && requestId === lookupRequestId) {
        lookupLoading.value = false
      }
    }
  }

  async function submitGrant(
    username: string = accountName.value,
    role: GrantableCourseRole = selectedRole.value,
  ): Promise<void> {
    const trimmed = username.trim()
    if (!trimmed) {
      lookupError.value = '请输入目标账号名。'
      return
    }
    const courseId = activeCourseId.value
    if (!courseId) {
      actionError.value = '请先加载课程。'
      return
    }

    const session = courseSessionVersion
    const opSeq = ++operationVersion
    const requestId = ++grantRequestId
    grantLoading.value = true
    lookupError.value = ''
    actionError.value = ''
    refreshError.value = ''
    notice.value = ''
    let targetId: string | null = null

    try {
      const cached = lookupResult.value?.username === trimmed ? lookupResult.value : null
      const found = cached ?? (await deps.lookupAccount(courseId, trimmed))
      if (session !== courseSessionVersion) return
      if (opSeq < latestFeedbackSeq) return

      if (pendingUserIds.has(found.id)) {
        actionError.value = '该成员正在处理中，请稍后重试。'
        return
      }

      lookupResult.value = found
      targetId = found.id
      markPending(pendingUserIds, found.id)
      markPending(formPendingUserIds, found.id)

      const mutation = await deps.grantMember(courseId, found.id, role)
      if (session !== courseSessionVersion) return
      if (opSeq < latestFeedbackSeq) return
      latestFeedbackSeq = opSeq

      actionError.value = ''
      notice.value = mutation.created
        ? `已为 ${mutation.member.username} 授予${deps.roleLabel(role)}权限`
        : `已将 ${mutation.member.username} 调整为${deps.roleLabel(role)}权限`
      accountName.value = ''
      lookupResult.value = null
      await refreshMembers(courseId)
    } catch (failure) {
      if (session !== courseSessionVersion) return
      if (opSeq < latestFeedbackSeq) return
      latestFeedbackSeq = opSeq
      if (deps.isUserNotFound(failure)) {
        lookupError.value = deps.formatError(failure, 'lookup')
      } else {
        actionError.value = deps.formatError(failure, 'grant')
      }
    } finally {
      if (targetId !== null && session === courseSessionVersion) {
        releasePending(pendingUserIds, targetId)
        releasePending(formPendingUserIds, targetId)
      }
      if (session === courseSessionVersion && requestId === grantRequestId) {
        grantLoading.value = false
      }
    }
  }

  async function changeRole(member: CourseMember, role: GrantableCourseRole): Promise<void> {
    const courseId = activeCourseId.value
    if (!courseId) return
    if (!members.value.some((item) => item.userId === member.userId)) return
    if (memberBusyId.value) return
    if (member.role === role) return
    // A form grant already owns this user; do not start a competing row write.
    if (formPendingUserIds.has(member.userId)) return

    const session = courseSessionVersion
    const opSeq = ++operationVersion
    const requestId = ++rowRequestId
    memberBusyId.value = member.userId
    markPending(pendingUserIds, member.userId)
    actionError.value = ''
    refreshError.value = ''
    notice.value = ''
    lookupError.value = ''
    confirmingRevokeId.value = null

    try {
      await deps.grantMember(courseId, member.userId, role)
      if (session !== courseSessionVersion) return
      if (opSeq < latestFeedbackSeq) return
      latestFeedbackSeq = opSeq
      actionError.value = ''
      notice.value = `已将 ${member.username} 调整为${deps.roleLabel(role)}权限`
      await refreshMembers(courseId)
    } catch (failure) {
      if (session !== courseSessionVersion) return
      if (opSeq < latestFeedbackSeq) return
      latestFeedbackSeq = opSeq
      actionError.value = deps.formatError(failure, 'grant')
    } finally {
      if (session === courseSessionVersion) releasePending(pendingUserIds, member.userId)
      if (session === courseSessionVersion && requestId === rowRequestId) {
        memberBusyId.value = null
      }
    }
  }

  async function revokeMember(member: CourseMember): Promise<void> {
    const courseId = activeCourseId.value
    if (!courseId) return
    // Never act on a stale row object that has already been removed locally.
    if (!members.value.some((item) => item.userId === member.userId)) return
    if (memberBusyId.value) return

    const session = courseSessionVersion
    const opSeq = ++operationVersion
    const requestId = ++rowRequestId
    memberBusyId.value = member.userId
    markPending(pendingUserIds, member.userId)
    actionError.value = ''
    refreshError.value = ''
    notice.value = ''
    lookupError.value = ''

    try {
      await deps.revokeMember(courseId, member.userId)
      if (session !== courseSessionVersion) return
      if (confirmingRevokeId.value === member.userId) confirmingRevokeId.value = null
      // Remove locally before refreshing so a failed refresh (for example 503)
      // or an interleaved query cannot leave the revoked row visible and re-grantable.
      removeMember(member.userId)
      if (opSeq < latestFeedbackSeq) return
      latestFeedbackSeq = opSeq
      actionError.value = ''
      notice.value = `已撤销 ${member.username} 的课程权限`
      await refreshMembers(courseId)
    } catch (failure) {
      if (session !== courseSessionVersion) return
      if (deps.isMemberNotFound(failure)) {
        if (confirmingRevokeId.value === member.userId) confirmingRevokeId.value = null
        removeMember(member.userId)
      }
      if (opSeq < latestFeedbackSeq) return
      latestFeedbackSeq = opSeq
      actionError.value = deps.formatError(failure, 'revoke')
      if (deps.isMemberNotFound(failure) || deps.isMemberStaleError(failure)) {
        await refreshMembers(courseId)
      }
    } finally {
      if (session === courseSessionVersion) releasePending(pendingUserIds, member.userId)
      if (session === courseSessionVersion && requestId === rowRequestId) {
        memberBusyId.value = null
      }
    }
  }

  async function retryRefresh(): Promise<boolean> {
    const courseId = activeCourseId.value
    if (!courseId || refreshing.value) return false

    const session = courseSessionVersion
    refreshing.value = true
    try {
      return await refreshMembers(courseId)
    } finally {
      if (session === courseSessionVersion) refreshing.value = false
    }
  }

  return {
    activeCourseId,
    members,
    loading,
    hasLoaded,
    loadError,
    refreshError,
    refreshing,
    actionError,
    notice,
    lookupLoading,
    grantLoading,
    lookupResult,
    lookupError,
    memberBusyId,
    confirmingRevokeId,
    accountName,
    selectedRole,
    loadCourse,
    reset,
    lookupAccount,
    submitGrant,
    changeRole,
    revokeMember,
    retryRefresh,
    clearLookup,
  }
}
