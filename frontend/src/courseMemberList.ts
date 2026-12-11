import { ref } from 'vue'

import type {
  CourseMember,
  CourseRole,
  GrantCourseMemberResult,
  GrantableCourseRole,
  UserIdentity,
} from './api'

const ROLE_ORDER: Record<CourseRole, number> = {
  teacher: 0,
  ta: 1,
  student: 2,
}

function compareStrings(left: string, right: string): number {
  if (left < right) return -1
  if (left > right) return 1
  return 0
}

function compareTimestamps(left: string, right: string): number {
  const leftMs = Date.parse(left)
  const rightMs = Date.parse(right)
  if (Number.isFinite(leftMs) && Number.isFinite(rightMs) && leftMs !== rightMs) {
    return leftMs - rightMs
  }
  return compareStrings(left, right)
}

function compareMembers(left: CourseMember, right: CourseMember): number {
  const roleDiff = ROLE_ORDER[left.role] - ROLE_ORDER[right.role]
  if (roleDiff !== 0) return roleDiff

  const createdDiff = compareTimestamps(left.createdAt, right.createdAt)
  if (createdDiff !== 0) return createdDiff

  const usernameDiff = compareStrings(left.username, right.username)
  if (usernameDiff !== 0) return usernameDiff

  return compareStrings(left.userId, right.userId)
}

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

  function upsertMember(member: CourseMember): void {
    // Invalidate any in-flight list response so a stale refresh cannot put an
    // outdated role back or drop the member we just granted.
    listRequestVersion += 1
    const existingIndex = members.value.findIndex((item) => item.userId === member.userId)
    if (existingIndex !== -1) {
      const next = [...members.value]
      next[existingIndex] = member
      members.value = next
      return
    }

    const insertIndex = members.value.findIndex((item) => compareMembers(member, item) < 0)
    const next = [...members.value]
    if (insertIndex === -1) next.push(member)
    else next.splice(insertIndex, 0, member)
    members.value = next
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
    upsertMember,
    removeMember,
    resetMembers,
  }
}

export type CourseMemberErrorContext = 'load' | 'lookup' | 'grant' | 'revoke'

export type CourseMemberMutationEvent =
  | { type: 'granted'; courseId: string; member: CourseMember; created: boolean }
  | { type: 'revoked'; courseId: string; userId: string }
  | { type: 'failed'; courseId: string; userId: string | null; stale: boolean; memberNotFound: boolean }

export interface PendingWriteToken {
  updateTarget: (userId: string | null, canonicalUsername?: string | null) => void
  markDispatched: () => void
  isDispatched: () => boolean
  release: () => void
}

export interface CourseMemberPendingStore {
  getEpoch: () => number
  acquire: (courseId: string, userId: string | null, username: string | null) => PendingWriteToken
  isPending: (courseId: string, userId: string | null, username: string | null) => boolean
  isUserIdPending: (courseId: string, userId: string) => boolean
  subscribe: (
    courseId: string,
    sessionKey: object,
    listener: (event: CourseMemberMutationEvent) => void,
  ) => () => void
  notify: (
    courseId: string,
    event: CourseMemberMutationEvent,
    sourceEpoch: number,
    excludeSessionKey?: object,
  ) => void
  clear: () => void
}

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
  pendingStore?: CourseMemberPendingStore
}

type PendingCounts = Map<string, number>

interface CoursePendingBucket {
  userIds: PendingCounts
  usernames: PendingCounts
  listeners: Map<object, (event: CourseMemberMutationEvent) => void>
}

function markPending(counts: PendingCounts, key: string): void {
  counts.set(key, (counts.get(key) ?? 0) + 1)
}

function releasePending(counts: PendingCounts, key: string): void {
  const next = (counts.get(key) ?? 1) - 1
  if (next > 0) counts.set(key, next)
  else counts.delete(key)
}

/**
 * Creates a session-scoped registry of in-flight member write operations keyed
 * by courseId + userId/username so mutual exclusion survives panel unmount/reopen.
 */
export function createCourseMemberPendingStore(): CourseMemberPendingStore {
  let epoch = 0
  const version = ref(0)
  const courses = new Map<string, CoursePendingBucket>()

  function getOrCreateBucket(courseId: string): CoursePendingBucket {
    let bucket = courses.get(courseId)
    if (!bucket) {
      bucket = {
        userIds: new Map(),
        usernames: new Map(),
        listeners: new Map(),
      }
      courses.set(courseId, bucket)
    }
    return bucket
  }

  function cleanupBucketIfEmpty(courseId: string, bucket: CoursePendingBucket): void {
    if (bucket.userIds.size === 0 && bucket.usernames.size === 0 && bucket.listeners.size === 0) {
      courses.delete(courseId)
    }
  }

  return {
    getEpoch(): number {
      return epoch
    },
    acquire(courseId: string, userId: string | null, username: string | null): PendingWriteToken {
      const tokenEpoch = epoch
      let released = false
      let dispatched = false
      let trackedUserId = userId
      const trackedUsernames = new Set<string>()

      const bucket = getOrCreateBucket(courseId)
      if (userId) markPending(bucket.userIds, userId)
      if (username) {
        markPending(bucket.usernames, username)
        trackedUsernames.add(username)
      }
      version.value += 1

      return {
        updateTarget(nextUserId: string | null, canonicalUsername?: string | null): void {
          if (released || tokenEpoch !== epoch) return
          const currentBucket = getOrCreateBucket(courseId)
          if (nextUserId !== trackedUserId) {
            if (trackedUserId) releasePending(currentBucket.userIds, trackedUserId)
            if (nextUserId) markPending(currentBucket.userIds, nextUserId)
            trackedUserId = nextUserId
          }
          if (canonicalUsername && !trackedUsernames.has(canonicalUsername)) {
            markPending(currentBucket.usernames, canonicalUsername)
            trackedUsernames.add(canonicalUsername)
          }
          version.value += 1
        },
        markDispatched(): void {
          dispatched = true
        },
        isDispatched(): boolean {
          return dispatched
        },
        release(): void {
          if (released) return
          released = true
          if (tokenEpoch !== epoch) return
          const currentBucket = courses.get(courseId)
          if (!currentBucket) return
          if (trackedUserId) releasePending(currentBucket.userIds, trackedUserId)
          for (const name of trackedUsernames) {
            releasePending(currentBucket.usernames, name)
          }
          cleanupBucketIfEmpty(courseId, currentBucket)
          version.value += 1
        },
      }
    },
    isPending(courseId: string, userId: string | null, username: string | null): boolean {
      void version.value
      const bucket = courses.get(courseId)
      if (!bucket) return false
      return (userId !== null && bucket.userIds.has(userId))
        || (username !== null && bucket.usernames.has(username))
    },
    isUserIdPending(courseId: string, userId: string): boolean {
      void version.value
      return courses.get(courseId)?.userIds.has(userId) ?? false
    },
    subscribe(
      courseId: string,
      sessionKey: object,
      listener: (event: CourseMemberMutationEvent) => void,
    ): () => void {
      const bucket = getOrCreateBucket(courseId)
      bucket.listeners.set(sessionKey, listener)
      return () => {
        const currentBucket = courses.get(courseId)
        if (!currentBucket) return
        currentBucket.listeners.delete(sessionKey)
        cleanupBucketIfEmpty(courseId, currentBucket)
      }
    },
    notify(
      courseId: string,
      event: CourseMemberMutationEvent,
      sourceEpoch: number,
      excludeSessionKey?: object,
    ): void {
      if (sourceEpoch !== epoch) return
      const bucket = courses.get(courseId)
      if (!bucket) return
      for (const [key, listener] of [...bucket.listeners.entries()]) {
        if (key !== excludeSessionKey) listener(event)
      }
    },
    clear(): void {
      epoch += 1
      courses.clear()
      version.value += 1
    },
  }
}

export const defaultCourseMemberPendingStore = createCourseMemberPendingStore()

export function resetDefaultCourseMemberPendingStore(): void {
  defaultCourseMemberPendingStore.clear()
}

/**
 * Owns the asynchronous state machine behind CourseMembersPanel.
 *
 * Two layers of monotonic counters keep concurrent responses honest:
 * - `courseSessionVersion` invalidates work started for another course/reset.
 * - `mutationVersion` + per-user `userCompletedSeq` allow mutations on different
 *   members (and `lookupAccount`) to proceed independently while preventing an
 *   older stale response for the same user from overwriting a newer completion.
 */
export function useCourseMembersManager(deps: CourseMembersManagerDeps) {
  const pendingStore = deps.pendingStore ?? createCourseMemberPendingStore()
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
    upsertMember,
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
  let mutationVersion = 0
  let lookupRequestId = 0
  let grantRequestId = 0
  let rowRequestId = 0
  let retryRequestId = 0

  let currentSessionKey: object = {}
  let unsubscribeCourse: (() => void) | null = null
  const undispatchedTokens = new Set<PendingWriteToken>()
  const userCompletedSeq = new Map<string, number>()

  function isTargetPending(userId: string | null, username: string | null): boolean {
    const courseId = activeCourseId.value
    if (!courseId) return false
    return pendingStore.isPending(courseId, userId, username)
  }

  function isMemberPending(member: Pick<CourseMember, 'userId' | 'username'>): boolean {
    return isTargetPending(member.userId, member.username)
  }

  function recordUserCompletion(userId: string, opSeq: number): void {
    const current = userCompletedSeq.get(userId) ?? 0
    if (opSeq > current) userCompletedSeq.set(userId, opSeq)
  }

  function hasNewerUserCompletion(userId: string, opSeq: number): boolean {
    return opSeq < (userCompletedSeq.get(userId) ?? 0)
  }

  async function triggerRefresh(courseId: string): Promise<boolean> {
    // Supersede any pending manual retry so a stalled retryRefresh cannot keep
    // the retry button disabled after a newer mutation-driven refresh fails.
    retryRequestId += 1
    refreshing.value = false
    return refreshMembers(courseId)
  }

  function handleExternalMutationEvent(event: CourseMemberMutationEvent): void {
    if (activeCourseId.value !== event.courseId) return
    if (event.type === 'granted') {
      if (confirmingRevokeId.value === event.member.userId) confirmingRevokeId.value = null
      if (hasLoaded.value) {
        upsertMember(event.member)
        void triggerRefresh(event.courseId)
      } else {
        void loadMembers(event.courseId)
      }
      return
    }
    if (event.type === 'revoked') {
      if (confirmingRevokeId.value === event.userId) confirmingRevokeId.value = null
      if (hasLoaded.value) {
        removeMember(event.userId)
        void triggerRefresh(event.courseId)
      } else {
        void loadMembers(event.courseId)
      }
      return
    }
    if (event.memberNotFound && event.userId) {
      if (confirmingRevokeId.value === event.userId) confirmingRevokeId.value = null
      if (hasLoaded.value) {
        removeMember(event.userId)
        void triggerRefresh(event.courseId)
      } else {
        void loadMembers(event.courseId)
      }
      return
    }
    if (event.stale) {
      if (hasLoaded.value) void triggerRefresh(event.courseId)
      else void loadMembers(event.courseId)
    }
  }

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
    userCompletedSeq.clear()
  }

  function beginSession(courseId: string): void {
    for (const token of undispatchedTokens) token.release()
    undispatchedTokens.clear()
    unsubscribeCourse?.()
    unsubscribeCourse = null
    currentSessionKey = {}
    courseSessionVersion += 1
    mutationVersion += 1
    lookupRequestId += 1
    grantRequestId += 1
    rowRequestId += 1
    retryRequestId += 1
    activeCourseId.value = courseId
    refreshing.value = false
    clearTransientState()
    if (courseId) {
      unsubscribeCourse = pendingStore.subscribe(courseId, currentSessionKey, handleExternalMutationEvent)
    }
  }

  async function handleRowMutationFailure(
    courseId: string,
    userId: string,
    opSeq: number,
    context: 'grant' | 'revoke',
    failure: unknown,
  ): Promise<void> {
    if (hasNewerUserCompletion(userId, opSeq)) return
    const memberNotFound = deps.isMemberNotFound(failure)
    if (memberNotFound) {
      recordUserCompletion(userId, opSeq)
      if (confirmingRevokeId.value === userId) confirmingRevokeId.value = null
      removeMember(userId)
    }
    actionError.value = deps.formatError(failure, context)
    if (
      memberNotFound
      || deps.isMemberStaleError(failure)
      || (context === 'grant' && deps.isUserNotFound(failure))
    ) {
      await triggerRefresh(courseId)
    }
  }

  async function loadCourse(courseId: string = activeCourseId.value): Promise<void> {
    const trimmed = courseId.trim()
    if (!trimmed) {
      loadError.value = '请输入课程 ID。'
      return
    }

    beginSession(trimmed)
    await loadMembers(trimmed)
  }

  function reset(): void {
    resetMembers()
    beginSession('')
  }

  async function lookupAccount(username: string = accountName.value): Promise<void> {
    if (lookupLoading.value || grantLoading.value) return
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
    const requestId = ++lookupRequestId
    lookupLoading.value = true
    clearLookup()
    notice.value = ''

    try {
      const result = await deps.lookupAccount(courseId, trimmed)
      if (session !== courseSessionVersion || requestId !== lookupRequestId) return
      lookupResult.value = result
      notice.value = `已找到账号 ${result.username}`
    } catch (failure) {
      if (session !== courseSessionVersion || requestId !== lookupRequestId) return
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
    if (grantLoading.value || lookupLoading.value) return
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

    const knownMember = members.value.find((item) => item.username === trimmed)
    const cachedLookup = lookupResult.value?.username === trimmed ? lookupResult.value : null
    const knownUserId = knownMember?.userId ?? cachedLookup?.id ?? null
    if (pendingStore.isPending(courseId, knownUserId, trimmed)) {
      actionError.value = '该成员正在处理中，请稍后重试。'
      return
    }

    const session = courseSessionVersion
    const sessionKey = currentSessionKey
    const storeEpoch = pendingStore.getEpoch()
    const opSeq = ++mutationVersion
    const requestId = ++grantRequestId
    grantLoading.value = true
    lookupError.value = ''
    actionError.value = ''
    notice.value = ''
    if (knownUserId && confirmingRevokeId.value === knownUserId) {
      confirmingRevokeId.value = null
    }
    let lockedUserId: string | null = knownUserId
    const token = pendingStore.acquire(courseId, lockedUserId, trimmed)
    undispatchedTokens.add(token)

    try {
      const found = cachedLookup ?? (await deps.lookupAccount(courseId, trimmed))
      if (session !== courseSessionVersion) return

      if (lockedUserId !== found.id) {
        if (pendingStore.isUserIdPending(courseId, found.id)) {
          actionError.value = '该成员正在处理中，请稍后重试。'
          return
        }
        lockedUserId = found.id
        token.updateTarget(found.id, found.username)
      } else if (found.username !== trimmed) {
        token.updateTarget(lockedUserId, found.username)
      }

      if (confirmingRevokeId.value === found.id) {
        confirmingRevokeId.value = null
      }
      lookupResult.value = found

      undispatchedTokens.delete(token)
      token.markDispatched()

      const mutation = await deps.grantMember(courseId, found.id, role)
      if (session !== courseSessionVersion) {
        token.release()
        pendingStore.notify(
          courseId,
          { type: 'granted', courseId, member: mutation.member, created: mutation.created },
          storeEpoch,
          sessionKey,
        )
        return
      }
      if (hasNewerUserCompletion(mutation.member.userId, opSeq)) return

      recordUserCompletion(mutation.member.userId, opSeq)
      if (confirmingRevokeId.value === mutation.member.userId) {
        confirmingRevokeId.value = null
      }
      upsertMember(mutation.member)
      actionError.value = ''
      notice.value = mutation.created
        ? `已为 ${mutation.member.username} 授予${deps.roleLabel(role)}权限`
        : `已将 ${mutation.member.username} 调整为${deps.roleLabel(role)}权限`
      accountName.value = ''
      lookupResult.value = null
      await triggerRefresh(courseId)
    } catch (failure) {
      if (session !== courseSessionVersion) {
        token.release()
        if (token.isDispatched()) {
          pendingStore.notify(
            courseId,
            {
              type: 'failed',
              courseId,
              userId: lockedUserId,
              stale: deps.isMemberStaleError(failure) || deps.isUserNotFound(failure),
              memberNotFound: deps.isMemberNotFound(failure),
            },
            storeEpoch,
            sessionKey,
          )
        }
        return
      }
      if (lockedUserId !== null && hasNewerUserCompletion(lockedUserId, opSeq)) return
      if (deps.isUserNotFound(failure)) {
        lookupResult.value = null
        lookupError.value = deps.formatError(failure, 'lookup')
      } else {
        actionError.value = deps.formatError(failure, 'grant')
      }
    } finally {
      undispatchedTokens.delete(token)
      token.release()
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
    // Prevent concurrent writes on the same member across form and row controls.
    if (isMemberPending(member)) {
      actionError.value = '该成员正在处理中，请稍后重试。'
      return
    }

    const session = courseSessionVersion
    const sessionKey = currentSessionKey
    const storeEpoch = pendingStore.getEpoch()
    const opSeq = ++mutationVersion
    const requestId = ++rowRequestId
    memberBusyId.value = member.userId
    const token = pendingStore.acquire(courseId, member.userId, member.username)
    token.markDispatched()
    actionError.value = ''
    notice.value = ''
    confirmingRevokeId.value = null

    try {
      const mutation = await deps.grantMember(courseId, member.userId, role)
      if (session !== courseSessionVersion) {
        token.release()
        pendingStore.notify(
          courseId,
          { type: 'granted', courseId, member: mutation.member, created: mutation.created },
          storeEpoch,
          sessionKey,
        )
        return
      }
      if (hasNewerUserCompletion(mutation.member.userId, opSeq)) return

      recordUserCompletion(mutation.member.userId, opSeq)
      upsertMember(mutation.member)
      actionError.value = ''
      notice.value = `已将 ${mutation.member.username} 调整为${deps.roleLabel(role)}权限`
      await triggerRefresh(courseId)
    } catch (failure) {
      if (session !== courseSessionVersion) {
        token.release()
        pendingStore.notify(
          courseId,
          {
            type: 'failed',
            courseId,
            userId: member.userId,
            stale: deps.isMemberStaleError(failure) || deps.isUserNotFound(failure),
            memberNotFound: deps.isMemberNotFound(failure),
          },
          storeEpoch,
          sessionKey,
        )
        return
      }
      await handleRowMutationFailure(courseId, member.userId, opSeq, 'grant', failure)
    } finally {
      token.release()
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
    // Keep role updates and revocations mutually exclusive per member so an
    // earlier delayed POST cannot reach the server after DELETE and re-grant.
    if (isMemberPending(member)) {
      actionError.value = '该成员正在处理中，请稍后重试。'
      return
    }

    const session = courseSessionVersion
    const sessionKey = currentSessionKey
    const storeEpoch = pendingStore.getEpoch()
    const opSeq = ++mutationVersion
    const requestId = ++rowRequestId
    memberBusyId.value = member.userId
    const token = pendingStore.acquire(courseId, member.userId, member.username)
    token.markDispatched()
    actionError.value = ''
    notice.value = ''

    try {
      await deps.revokeMember(courseId, member.userId)
      if (session !== courseSessionVersion) {
        token.release()
        pendingStore.notify(
          courseId,
          { type: 'revoked', courseId, userId: member.userId },
          storeEpoch,
          sessionKey,
        )
        return
      }
      if (hasNewerUserCompletion(member.userId, opSeq)) return
      recordUserCompletion(member.userId, opSeq)
      if (confirmingRevokeId.value === member.userId) confirmingRevokeId.value = null
      // Remove locally before refreshing so a failed refresh (for example 503)
      // or an interleaved query cannot leave the revoked row visible and re-grantable.
      removeMember(member.userId)
      actionError.value = ''
      notice.value = `已撤销 ${member.username} 的课程权限`
      await triggerRefresh(courseId)
    } catch (failure) {
      if (session !== courseSessionVersion) {
        token.release()
        pendingStore.notify(
          courseId,
          {
            type: 'failed',
            courseId,
            userId: member.userId,
            stale: deps.isMemberStaleError(failure),
            memberNotFound: deps.isMemberNotFound(failure),
          },
          storeEpoch,
          sessionKey,
        )
        return
      }
      await handleRowMutationFailure(courseId, member.userId, opSeq, 'revoke', failure)
    } finally {
      token.release()
      if (session === courseSessionVersion && requestId === rowRequestId) {
        memberBusyId.value = null
      }
    }
  }

  async function retryRefresh(): Promise<boolean> {
    const courseId = activeCourseId.value
    if (!courseId || refreshing.value) return false

    const session = courseSessionVersion
    const requestId = ++retryRequestId
    refreshing.value = true
    try {
      return await refreshMembers(courseId)
    } finally {
      if (session === courseSessionVersion && requestId === retryRequestId) {
        refreshing.value = false
      }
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
    isMemberPending,
  }
}
