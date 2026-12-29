import { computed, ref } from 'vue'

import type {
  CourseFeedbackHandled,
  CourseFeedbackItem,
  CourseFeedbackList,
  CourseFeedbackQuery,
  FeedbackStatusFilter,
  FeedbackTargetType,
} from './api'

export type FeedbackErrorContext = 'load' | 'refresh' | 'postWriteRefresh' | 'handle'
export type FeedbackRefreshReason = 'manual' | 'afterHandle' | 'afterNotFound'

export interface LoadedFeedbackQuery {
  status: FeedbackStatusFilter
  targetType: FeedbackTargetType | ''
  videoId: string
  page: number
}

export type FeedbackMutationEvent =
  | { type: 'handled'; courseId: string; result: CourseFeedbackHandled; eventId?: number }
  | { type: 'not_found'; courseId: string; feedbackId: string; eventId?: number }

export interface PendingFeedbackToken {
  release: () => void
}

export interface FeedbackPendingStore {
  getEpoch: () => number
  acquire: (courseId: string, feedbackId: string) => PendingFeedbackToken
  isPending: (courseId: string, feedbackId: string) => boolean
  subscribe: (
    courseId: string,
    sessionKey: object,
    listener: (event: FeedbackMutationEvent) => void,
  ) => () => void
  notify: (
    courseId: string,
    event: FeedbackMutationEvent,
    sourceEpoch: number,
    excludeSessionKey?: object,
  ) => void
  clear: () => void
}

interface CourseFeedbackBucket {
  pendingCounts: Map<string, number>
  listeners: Map<object, (event: FeedbackMutationEvent) => void>
}

export function createFeedbackPendingStore(): FeedbackPendingStore {
  let epoch = 0
  const version = ref(0)
  const buckets = new Map<string, CourseFeedbackBucket>()

  function getOrCreate(courseId: string): CourseFeedbackBucket {
    let bucket = buckets.get(courseId)
    if (!bucket) {
      bucket = { pendingCounts: new Map(), listeners: new Map() }
      buckets.set(courseId, bucket)
    }
    return bucket
  }

  function cleanup(courseId: string, bucket: CourseFeedbackBucket): void {
    if (bucket.pendingCounts.size === 0 && bucket.listeners.size === 0) {
      buckets.delete(courseId)
    }
  }

  return {
    getEpoch(): number {
      return epoch
    },
    acquire(courseId: string, feedbackId: string): PendingFeedbackToken {
      const tokenEpoch = epoch
      let released = false
      const bucket = getOrCreate(courseId)
      bucket.pendingCounts.set(feedbackId, (bucket.pendingCounts.get(feedbackId) ?? 0) + 1)
      version.value += 1

      return {
        release(): void {
          if (released) return
          released = true
          if (tokenEpoch !== epoch) return
          const current = buckets.get(courseId)
          if (!current) return
          const next = (current.pendingCounts.get(feedbackId) ?? 1) - 1
          if (next > 0) current.pendingCounts.set(feedbackId, next)
          else current.pendingCounts.delete(feedbackId)
          cleanup(courseId, current)
          version.value += 1
        },
      }
    },
    isPending(courseId: string, feedbackId: string): boolean {
      void version.value
      return buckets.get(courseId)?.pendingCounts.has(feedbackId) ?? false
    },
    subscribe(
      courseId: string,
      sessionKey: object,
      listener: (event: FeedbackMutationEvent) => void,
    ): () => void {
      const bucket = getOrCreate(courseId)
      bucket.listeners.set(sessionKey, listener)
      return () => {
        const current = buckets.get(courseId)
        if (!current) return
        current.listeners.delete(sessionKey)
        cleanup(courseId, current)
      }
    },
    notify(
      courseId: string,
      event: FeedbackMutationEvent,
      sourceEpoch: number,
      excludeSessionKey?: object,
    ): void {
      if (sourceEpoch !== epoch) return
      const bucket = buckets.get(courseId)
      if (!bucket) return
      for (const [key, listener] of [...bucket.listeners.entries()]) {
        if (key !== excludeSessionKey) listener(event)
      }
    },
    clear(): void {
      epoch += 1
      buckets.clear()
      version.value += 1
    },
  }
}

export const defaultFeedbackPendingStore = createFeedbackPendingStore()

let nextMutationEventId = 0

export function resetDefaultFeedbackPendingStore(): void {
  defaultFeedbackPendingStore.clear()
}

export interface CourseFeedbackManagerDeps {
  listFeedback: (
    courseId: string,
    query: CourseFeedbackQuery,
    signal?: AbortSignal,
  ) => Promise<CourseFeedbackList>
  handleFeedback: (courseId: string, feedbackId: string) => Promise<CourseFeedbackHandled>
  formatError: (failure: unknown, context: FeedbackErrorContext) => string
  isUnauthorized?: (failure: unknown) => boolean
  isForbidden?: (failure: unknown) => boolean
  isFeedbackNotFound?: (failure: unknown) => boolean
  onSessionExpired?: () => void
  onAccessDenied?: () => void
  pendingStore?: FeedbackPendingStore
  pageSize?: number
}

function isAbortError(failure: unknown): boolean {
  return failure instanceof DOMException && failure.name === 'AbortError'
}

export function feedbackTargetTypeLabel(targetType: FeedbackTargetType): string {
  return targetType === 'subtitle_segment' ? '字幕片段' : '章节'
}

export function feedbackStatusLabel(status: 'pending' | 'handled'): string {
  return status === 'pending' ? '未处理' : '已处理'
}

export function useCourseFeedbackManager(deps: CourseFeedbackManagerDeps) {
  const pendingStore = deps.pendingStore ?? createFeedbackPendingStore()
  const pageSize = ref(deps.pageSize ?? 50)

  const activeCourseId = ref('')
  const items = ref<CourseFeedbackItem[]>([])
  const page = ref(1)
  const total = ref(0)
  const pendingTotal = ref<number | null>(null)
  const pendingTotalStale = ref(false)
  const statusFilter = ref<FeedbackStatusFilter>('pending')
  const targetTypeFilter = ref<FeedbackTargetType | ''>('')
  const videoIdFilter = ref('')
  const loadedQuery = ref<LoadedFeedbackQuery | null>(null)

  const loading = ref(false)
  const refreshing = ref(false)
  const hasLoaded = ref(false)
  const accessDenied = ref(false)
  const loadError = ref('')
  const refreshError = ref('')
  const actionError = ref('')
  const notice = ref('')

  let courseSessionVersion = 0
  let listRequestVersion = 0
  let activeListController: AbortController | null = null
  let currentSessionKey: object = {}
  let unsubscribeCourse: (() => void) | null = null
  let pendingRefreshPage: number | null = null
  const lastRefreshReason = ref<FeedbackRefreshReason>('manual')
  const appliedEventIds = new Set<number>()

  const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)))
  const hasActiveFilters = computed(() =>
    statusFilter.value !== 'pending' || targetTypeFilter.value !== '' || videoIdFilter.value !== '',
  )
  const isTrulyEmpty = computed(() =>
    hasLoaded.value && items.value.length === 0 && total.value === 0 && !refreshError.value,
  )
  const needsSyncAfterEmptiedPage = computed(() =>
    hasLoaded.value && items.value.length === 0 && (total.value > 0 || Boolean(refreshError.value)),
  )

  function currentSnapshot(targetPage: number = page.value): LoadedFeedbackQuery {
    return {
      status: statusFilter.value,
      targetType: targetTypeFilter.value,
      videoId: videoIdFilter.value,
      page: targetPage,
    }
  }

  function isLoadedQueryCurrent(): boolean {
    const snap = loadedQuery.value
    return snap !== null
      && snap.status === statusFilter.value
      && snap.targetType === targetTypeFilter.value
      && snap.videoId === videoIdFilter.value
      && snap.page === page.value
  }

  function currentQuery(targetPage: number = page.value): CourseFeedbackQuery {
    return {
      status: statusFilter.value,
      targetType: targetTypeFilter.value || null,
      videoId: videoIdFilter.value || null,
      page: targetPage,
      pageSize: pageSize.value,
    }
  }

  function abortInFlightList(): void {
    activeListController?.abort()
    activeListController = null
  }

  function invalidateListRequests(): void {
    listRequestVersion += 1
    abortInFlightList()
    loading.value = false
    refreshing.value = false
  }

  function clearRestrictedData(): void {
    courseSessionVersion += 1
    invalidateListRequests()
    items.value = []
    total.value = 0
    pendingTotal.value = null
    pendingTotalStale.value = false
    loadedQuery.value = null
    hasLoaded.value = false
    pendingRefreshPage = null
    lastRefreshReason.value = 'manual'
    appliedEventIds.clear()
    refreshError.value = ''
    actionError.value = ''
    notice.value = ''
  }

  function invalidatePendingTotal(): void {
    if (pendingTotal.value !== null) {
      pendingTotal.value = null
      pendingTotalStale.value = true
    }
  }

  function isFeedbackPending(feedbackId: string): boolean {
    const courseId = activeCourseId.value
    if (!courseId) return false
    return pendingStore.isPending(courseId, feedbackId)
  }

  function computePostRemovalRefreshPage(shouldStepBack: boolean): number {
    if (shouldStepBack && items.value.length === 0 && page.value > 1) {
      return Math.min(page.value - 1, Math.max(1, totalPages.value))
    }
    return page.value
  }

  function applyHandledLocally(
    result: CourseFeedbackHandled,
    options: { eventId?: number } = {},
  ): 'applied' | 'reload' | 'duplicate' {
    if (options.eventId !== undefined) {
      if (appliedEventIds.has(options.eventId)) return 'duplicate'
      appliedEventIds.add(options.eventId)
    }
    // 仅当当前展示行确实属于当前筛选与页码时执行局部更新，防止把旧筛选的行带入新筛选视图。
    const matchesView = !loading.value && hasLoaded.value && isLoadedQueryCurrent()
    invalidateListRequests()
    if (!matchesView) {
      invalidatePendingTotal()
      return 'reload'
    }

    const index = items.value.findIndex((entry) => entry.feedbackId === result.feedbackId)
    const existing = index === -1 ? null : items.value[index]
    if (!existing) {
      // 目标不在当前页快照内时，无法判定当前快照是否已包含该次处理，不得盲目扣减 pendingTotal；
      // 置为待同步，等待刷新成功后以服务端计数为准。
      invalidatePendingTotal()
      return 'applied'
    }

    const transitionedFromPending = existing.status === 'pending'
    if (loadedQuery.value?.status === 'pending') {
      items.value = items.value.filter((entry) => entry.feedbackId !== result.feedbackId)
      total.value = Math.max(0, total.value - 1)
    } else {
      const next = [...items.value]
      next[index] = {
        ...existing,
        status: 'handled',
        handledBy: result.handledBy,
        handledAt: result.handledAt,
      }
      items.value = next
    }

    if (transitionedFromPending && pendingTotal.value !== null) {
      pendingTotal.value = Math.max(0, pendingTotal.value - 1)
    }
    return 'applied'
  }

  function removeMissingLocally(
    feedbackId: string,
    options: { eventId?: number } = {},
  ): 'applied' | 'reload' | 'duplicate' {
    if (options.eventId !== undefined) {
      if (appliedEventIds.has(options.eventId)) return 'duplicate'
      appliedEventIds.add(options.eventId)
    }
    const matchesView = !loading.value && hasLoaded.value && isLoadedQueryCurrent()
    invalidateListRequests()
    if (!matchesView) {
      invalidatePendingTotal()
      return 'reload'
    }

    const existing = items.value.find((entry) => entry.feedbackId === feedbackId)
    if (!existing) {
      invalidatePendingTotal()
      return 'applied'
    }

    items.value = items.value.filter((entry) => entry.feedbackId !== feedbackId)
    total.value = Math.max(0, total.value - 1)
    if (existing.status === 'pending' && pendingTotal.value !== null) {
      pendingTotal.value = Math.max(0, pendingTotal.value - 1)
    }
    return 'applied'
  }

  function refreshErrorContext(reason: FeedbackRefreshReason): FeedbackErrorContext {
    return reason === 'afterHandle' ? 'postWriteRefresh' : 'refresh'
  }

  async function fetchList(
    mode: 'load' | 'refresh',
    options: {
      allowPageClamp?: boolean
      targetPage?: number
      reason?: FeedbackRefreshReason
    } = {},
  ): Promise<boolean> {
    const courseId = activeCourseId.value
    if (!courseId) return false

    const allowPageClamp = options.allowPageClamp ?? true
    const requestedPage = options.targetPage ?? page.value
    const reason: FeedbackRefreshReason = options.reason ?? 'manual'

    const session = courseSessionVersion
    const requestId = ++listRequestVersion
    abortInFlightList()
    const controller = new AbortController()
    activeListController = controller

    if (mode === 'load') {
      // 切换筛选/页码或首次加载前立即清空旧视图行与查询快照，杜绝加载期间误操作旧筛选行；
      // 同时复位 accessDenied，避免 403 后重试遇到 503 时面板内重试按钮与筛选持续被禁用。
      items.value = []
      loadedQuery.value = null
      hasLoaded.value = false
      accessDenied.value = false
      pendingRefreshPage = null
      lastRefreshReason.value = 'manual'
      loading.value = true
      loadError.value = ''
      refreshError.value = ''
    } else {
      pendingRefreshPage = requestedPage
      lastRefreshReason.value = reason
      refreshing.value = true
      refreshError.value = ''
    }

    try {
      const response = await deps.listFeedback(courseId, currentQuery(requestedPage), controller.signal)
      if (session !== courseSessionVersion || requestId !== listRequestVersion) return false

      if (allowPageClamp && requestedPage > 1 && response.items.length === 0 && response.total > 0) {
        const clampedPage = Math.max(1, Math.ceil(response.total / pageSize.value))
        return await fetchList(mode, { allowPageClamp: false, targetPage: clampedPage, reason })
      }

      items.value = response.items
      page.value = response.page
      total.value = response.total
      pendingTotal.value = response.pendingTotal
      pendingTotalStale.value = false
      loadedQuery.value = currentSnapshot(response.page)
      hasLoaded.value = true
      accessDenied.value = false
      pendingRefreshPage = null
      lastRefreshReason.value = 'manual'
      appliedEventIds.clear()
      loadError.value = ''
      refreshError.value = ''
      return true
    } catch (failure) {
      if (isAbortError(failure)) return false
      if (session !== courseSessionVersion || requestId !== listRequestVersion) return false

      if (deps.isUnauthorized?.(failure)) {
        clearRestrictedData()
        deps.onSessionExpired?.()
        return false
      }
      if (deps.isForbidden?.(failure)) {
        clearRestrictedData()
        accessDenied.value = true
        loadError.value = deps.formatError(failure, mode === 'load' ? 'load' : refreshErrorContext(reason))
        deps.onAccessDenied?.()
        return false
      }

      if (mode === 'load') {
        items.value = []
        total.value = 0
        loadedQuery.value = null
        hasLoaded.value = false
        loadError.value = deps.formatError(failure, 'load')
      } else {
        refreshError.value = deps.formatError(failure, refreshErrorContext(reason))
      }
      return false
    } finally {
      if (activeListController === controller) activeListController = null
      if (session === courseSessionVersion && requestId === listRequestVersion) {
        loading.value = false
        refreshing.value = false
      }
    }
  }

  function handleExternalMutation(event: FeedbackMutationEvent): void {
    if (activeCourseId.value !== event.courseId || accessDenied.value) return
    if (event.type === 'handled') {
      const outcome = applyHandledLocally(event.result, { eventId: event.eventId })
      if (outcome === 'duplicate') return
      if (outcome === 'applied') {
        const nextPage = computePostRemovalRefreshPage(loadedQuery.value?.status === 'pending')
        void fetchList('refresh', { targetPage: nextPage, reason: 'afterHandle' })
      } else {
        void fetchList('load')
      }
      return
    }
    if (event.type === 'not_found') {
      const outcome = removeMissingLocally(event.feedbackId, { eventId: event.eventId })
      if (outcome === 'duplicate') return
      if (outcome === 'applied') {
        const nextPage = computePostRemovalRefreshPage(true)
        void fetchList('refresh', { targetPage: nextPage, reason: 'afterNotFound' })
      } else {
        void fetchList('load')
      }
    }
  }

  function beginSession(courseId: string): void {
    unsubscribeCourse?.()
    unsubscribeCourse = null
    currentSessionKey = {}
    courseSessionVersion += 1
    invalidateListRequests()
    activeCourseId.value = courseId
    page.value = 1
    statusFilter.value = 'pending'
    targetTypeFilter.value = ''
    videoIdFilter.value = ''
    accessDenied.value = false
    loadError.value = ''
    clearRestrictedData()
    if (courseId) {
      unsubscribeCourse = pendingStore.subscribe(courseId, currentSessionKey, handleExternalMutation)
    }
  }

  async function loadCourse(courseId: string): Promise<boolean> {
    const trimmed = courseId.trim()
    if (!trimmed) {
      beginSession('')
      return false
    }
    beginSession(trimmed)
    return await fetchList('load')
  }

  function reset(): void {
    beginSession('')
  }

  async function refresh(): Promise<boolean> {
    if (!activeCourseId.value) return false
    actionError.value = ''
    if (!hasLoaded.value || loadError.value || !isLoadedQueryCurrent()) {
      return await fetchList('load')
    }
    const targetPage = pendingRefreshPage ?? Math.min(page.value, totalPages.value)
    return await fetchList('refresh', { targetPage, reason: 'manual' })
  }

  async function retryRefresh(): Promise<boolean> {
    if (!activeCourseId.value || loading.value || refreshing.value) return false
    if (!hasLoaded.value || loadError.value || !isLoadedQueryCurrent()) {
      return await fetchList('load')
    }
    const targetPage = pendingRefreshPage ?? Math.min(page.value, totalPages.value)
    return await fetchList('refresh', { targetPage, reason: lastRefreshReason.value })
  }

  async function setStatusFilter(next: FeedbackStatusFilter): Promise<boolean> {
    if (statusFilter.value === next && !loadError.value) return false
    statusFilter.value = next
    page.value = 1
    actionError.value = ''
    notice.value = ''
    return await fetchList('load')
  }

  async function setTargetTypeFilter(next: FeedbackTargetType | ''): Promise<boolean> {
    if (targetTypeFilter.value === next && !loadError.value) return false
    targetTypeFilter.value = next
    page.value = 1
    actionError.value = ''
    notice.value = ''
    return await fetchList('load')
  }

  async function setVideoIdFilter(next: string): Promise<boolean> {
    if (videoIdFilter.value === next && !loadError.value) return false
    videoIdFilter.value = next
    page.value = 1
    actionError.value = ''
    notice.value = ''
    return await fetchList('load')
  }

  async function resetFilters(): Promise<boolean> {
    statusFilter.value = 'pending'
    targetTypeFilter.value = ''
    videoIdFilter.value = ''
    page.value = 1
    actionError.value = ''
    notice.value = ''
    return await fetchList('load')
  }

  async function goToPage(nextPage: number): Promise<boolean> {
    const normalized = Math.max(1, Math.min(nextPage, totalPages.value))
    if (normalized === page.value && !loadError.value) return false
    page.value = normalized
    actionError.value = ''
    notice.value = ''
    return await fetchList('load')
  }

  async function markHandled(item: CourseFeedbackItem): Promise<boolean> {
    const courseId = activeCourseId.value
    if (!courseId) return false
    if (loading.value || !hasLoaded.value || !isLoadedQueryCurrent()) return false
    if (item.status === 'handled') return false
    if (!items.value.some((entry) => entry.feedbackId === item.feedbackId)) return false
    if (pendingStore.isPending(courseId, item.feedbackId)) return false

    const session = courseSessionVersion
    const sessionKey = currentSessionKey
    const storeEpoch = pendingStore.getEpoch()
    const token = pendingStore.acquire(courseId, item.feedbackId)
    actionError.value = ''
    notice.value = ''

    try {
      const result = await deps.handleFeedback(courseId, item.feedbackId)
      token.release()
      const eventId = ++nextMutationEventId
      if (session !== courseSessionVersion) {
        pendingStore.notify(
          courseId,
          { type: 'handled', courseId, result, eventId },
          storeEpoch,
          sessionKey,
        )
        return true
      }

      const outcome = applyHandledLocally(result, { eventId })
      actionError.value = ''
      notice.value = '已将该反馈标记为已处理。'
      pendingStore.notify(
        courseId,
        { type: 'handled', courseId, result, eventId },
        storeEpoch,
        sessionKey,
      )

      if (outcome === 'applied') {
        const nextPage = computePostRemovalRefreshPage(loadedQuery.value?.status === 'pending')
        await fetchList('refresh', { targetPage: nextPage, reason: 'afterHandle' })
      } else if (outcome === 'reload') {
        await fetchList('load')
      }
      return true
    } catch (failure) {
      token.release()
      const eventId = ++nextMutationEventId
      if (session !== courseSessionVersion) {
        if (deps.isFeedbackNotFound?.(failure)) {
          pendingStore.notify(
            courseId,
            { type: 'not_found', courseId, feedbackId: item.feedbackId, eventId },
            storeEpoch,
            sessionKey,
          )
        }
        return false
      }

      if (deps.isUnauthorized?.(failure)) {
        clearRestrictedData()
        deps.onSessionExpired?.()
        return false
      }
      if (deps.isForbidden?.(failure)) {
        clearRestrictedData()
        accessDenied.value = true
        loadError.value = deps.formatError(failure, 'handle')
        deps.onAccessDenied?.()
        return false
      }
      if (deps.isFeedbackNotFound?.(failure)) {
        const outcome = removeMissingLocally(item.feedbackId, { eventId })
        actionError.value = deps.formatError(failure, 'handle')
        pendingStore.notify(
          courseId,
          { type: 'not_found', courseId, feedbackId: item.feedbackId, eventId },
          storeEpoch,
          sessionKey,
        )
        if (outcome === 'applied') {
          const nextPage = computePostRemovalRefreshPage(true)
          await fetchList('refresh', { targetPage: nextPage, reason: 'afterNotFound' })
        } else if (outcome === 'reload') {
          await fetchList('load')
        }
        return false
      }

      actionError.value = deps.formatError(failure, 'handle')
      return false
    }
  }

  return {
    activeCourseId,
    items,
    page,
    pageSize,
    total,
    totalPages,
    pendingTotal,
    pendingTotalStale,
    statusFilter,
    targetTypeFilter,
    videoIdFilter,
    loadedQuery,
    hasActiveFilters,
    isTrulyEmpty,
    needsSyncAfterEmptiedPage,
    lastRefreshReason,
    loading,
    refreshing,
    hasLoaded,
    accessDenied,
    loadError,
    refreshError,
    actionError,
    notice,
    loadCourse,
    reset,
    refresh,
    retryRefresh,
    setStatusFilter,
    setTargetTypeFilter,
    setVideoIdFilter,
    resetFilters,
    goToPage,
    markHandled,
    isFeedbackPending,
  }
}
