import assert from 'node:assert/strict'
import test from 'node:test'

import { ApiError } from '../src/api.ts'
import {
  createFeedbackPendingStore,
  useCourseFeedbackManager,
} from '../src/courseFeedback.ts'

function makeFeedback(id, overrides = {}) {
  return {
    feedbackId: id,
    targetType: 'subtitle_segment',
    targetId: `target-${id}`,
    videoId: 'video-1',
    videoTitle: '第 1 讲 导论',
    targetExcerpt: `字幕摘录 ${id}`,
    content: `错误说明 ${id}`,
    status: 'pending',
    submittedBy: 'student1',
    submittedAt: '2026-12-29T08:00:00Z',
    handledBy: null,
    handledAt: null,
    ...overrides,
  }
}

function makeList(items, { page = 1, pageSize = 50, total = items.length, pendingTotal } = {}) {
  return {
    items,
    page,
    pageSize,
    total,
    pendingTotal: pendingTotal ?? items.filter((item) => item.status === 'pending').length,
  }
}

function createManager(overrides = {}) {
  const callbacks = { expired: 0, denied: 0 }
  const manager = useCourseFeedbackManager({
    listFeedback: async () => makeList([]),
    handleFeedback: async (_courseId, feedbackId) => ({
      feedbackId,
      status: 'handled',
      handledBy: 'assistant1',
      handledAt: '2026-12-29T08:30:00Z',
    }),
    formatError: (failure, context) => `${context}:${failure instanceof ApiError ? failure.code ?? failure.status : String(failure)}`,
    isUnauthorized: (failure) => failure instanceof ApiError && failure.status === 401,
    isForbidden: (failure) => failure instanceof ApiError && failure.status === 403 && failure.code !== 'ORIGIN_FORBIDDEN',
    isFeedbackNotFound: (failure) => failure instanceof ApiError && (failure.code === 'FEEDBACK_NOT_FOUND' || failure.status === 404),
    onSessionExpired: () => { callbacks.expired += 1 },
    onAccessDenied: () => { callbacks.denied += 1 },
    ...overrides,
  })
  return { manager, callbacks }
}

test('不变量 1（读-写乱序）：旧 GET 晚到不得覆写刚标记为已处理的最新状态', async () => {
  const f1 = makeFeedback('fb-1')
  const f2 = makeFeedback('fb-2')
  const staleGet = Promise.withResolvers()
  const postHandleGet = Promise.withResolvers()
  const listCalls = [
    Promise.resolve(makeList([f1, f2], { pendingTotal: 2 })),
    staleGet.promise,
    postHandleGet.promise,
  ]

  const { manager } = createManager({
    listFeedback: () => listCalls.shift(),
  })

  await manager.loadCourse('course-1')
  assert.deepEqual(manager.items.value.map((item) => item.feedbackId), ['fb-1', 'fb-2'])

  // 发起一次慢刷新，期间完成标记处理
  const slowRefresh = manager.refresh()
  const handlePromise = manager.markHandled(f1)
  await Promise.resolve()

  // 在处理后刷新返回前，旧 GET 响应带着未处理的 fb-1 晚到，必须被丢弃
  staleGet.resolve(makeList([f1, f2], { pendingTotal: 2 }))
  assert.equal(await slowRefresh, false)
  assert.deepEqual(manager.items.value.map((item) => item.feedbackId), ['fb-2'])
  assert.equal(manager.pendingTotal.value, 1)

  postHandleGet.resolve(makeList([f2], { pendingTotal: 1 }))
  assert.equal(await handlePromise, true)
  assert.deepEqual(manager.items.value.map((item) => item.feedbackId), ['fb-2'])
  assert.equal(manager.pendingTotal.value, 1)
})

test('不变量 1（筛选乱序）：快速切换筛选条件时晚到的旧筛选结果不得覆盖新筛选结果', async () => {
  const slowHandled = Promise.withResolvers()
  const fastAll = Promise.withResolvers()
  const calls = []

  const { manager } = createManager({
    listFeedback: (_courseId, query) => {
      calls.push(query.status)
      if (calls.length === 1) return Promise.resolve(makeList([makeFeedback('p-1')]))
      if (query.status === 'handled') return slowHandled.promise
      return fastAll.promise
    },
  })

  await manager.loadCourse('course-1')
  const pHandled = manager.setStatusFilter('handled')
  const pAll = manager.setStatusFilter('all')

  fastAll.resolve(makeList([makeFeedback('a-1')], { pendingTotal: 1 }))
  assert.equal(await pAll, true)
  assert.deepEqual(manager.items.value.map((item) => item.feedbackId), ['a-1'])

  slowHandled.resolve(makeList([makeFeedback('h-1', { status: 'handled', handledBy: 'ta', handledAt: '2026-12-29T09:00:00Z' })]))
  assert.equal(await pHandled, false)
  assert.deepEqual(manager.items.value.map((item) => item.feedbackId), ['a-1'])
})

test('不变量 2（写成功 + 刷新失败 503）：pending 视图立即移除已处理行并保留可重试入口', async () => {
  const f1 = makeFeedback('fb-1')
  const f2 = makeFeedback('fb-2')
  let listCount = 0

  const { manager } = createManager({
    listFeedback: async () => {
      listCount += 1
      if (listCount === 1) return makeList([f1, f2], { pendingTotal: 2 })
      if (listCount === 2) throw new ApiError(503, 'COURSE_UNAVAILABLE')
      return makeList([f2], { pendingTotal: 1 })
    },
  })

  await manager.loadCourse('course-1')
  assert.equal(await manager.markHandled(f1), true)

  // 写成功 + 刷新 503：不残留可误操作的 fb-1，且提供可重试恢复入口（区分 postWriteRefresh 文案）
  assert.deepEqual(manager.items.value.map((item) => item.feedbackId), ['fb-2'])
  assert.equal(manager.pendingTotal.value, 1)
  assert.equal(manager.notice.value, '已将该反馈标记为已处理。')
  assert.equal(manager.refreshError.value, 'postWriteRefresh:COURSE_UNAVAILABLE')

  assert.equal(await manager.retryRefresh(), true)
  assert.equal(manager.refreshError.value, '')
  assert.deepEqual(manager.items.value.map((item) => item.feedbackId), ['fb-2'])
  assert.equal(manager.pendingTotal.value, 1)
})

test('不变量 2（all 视图写成功 + 刷新 503）：原位更新为已处理并展示处理人', async () => {
  const f1 = makeFeedback('fb-1')
  let listCount = 0

  const { manager } = createManager({
    listFeedback: async () => {
      listCount += 1
      if (listCount <= 2) return makeList([f1], { pendingTotal: 1 })
      throw new ApiError(503, 'COURSE_UNAVAILABLE')
    },
  })

  await manager.loadCourse('course-1')
  await manager.setStatusFilter('all')
  await manager.markHandled(f1)

  assert.equal(manager.items.value.length, 1)
  assert.equal(manager.items.value[0].status, 'handled')
  assert.equal(manager.items.value[0].handledBy, 'assistant1')
  assert.equal(manager.pendingTotal.value, 0)
  assert.equal(manager.refreshError.value, 'postWriteRefresh:COURSE_UNAVAILABLE')
})

test('不变量 2（筛选切换 503 后点击重试）：清空旧筛选行且重试走完整加载不残留双错误', async () => {
  let step = 0
  const { manager } = createManager({
    listFeedback: async () => {
      step += 1
      if (step === 1) return makeList([makeFeedback('p-1')])
      if (step === 2) throw new ApiError(503, 'COURSE_UNAVAILABLE')
      return makeList([makeFeedback('h-1', { status: 'handled', handledBy: 'teacher1', handledAt: '2026-12-29T09:00:00Z' })], { pendingTotal: 1 })
    },
  })

  await manager.loadCourse('course-1')
  assert.equal(await manager.setStatusFilter('handled'), false)
  assert.deepEqual(manager.items.value, [])
  assert.equal(manager.loadError.value, 'load:COURSE_UNAVAILABLE')
  assert.equal(manager.refreshError.value, '')

  assert.equal(await manager.refresh(), true)
  assert.equal(manager.loadError.value, '')
  assert.equal(manager.refreshError.value, '')
  assert.deepEqual(manager.items.value.map((item) => item.feedbackId), ['h-1'])
})

test('不变量 3（同目标防重、卸载重开跨实例锁与退登隔离）', async () => {
  const store = createFeedbackPendingStore()
  const f1 = makeFeedback('fb-1')
  const inFlightPatch = Promise.withResolvers()
  let patchCount = 0
  let refreshedOnReopened = 0

  const first = createManager({
    pendingStore: store,
    listFeedback: async () => makeList([f1], { pendingTotal: 1 }),
    handleFeedback: async () => {
      patchCount += 1
      return inFlightPatch.promise
    },
  }).manager

  await first.loadCourse('course-1')
  const firstRun = first.markHandled(f1)
  // 同目标二次点击被拦截
  assert.equal(await first.markHandled(f1), false)
  assert.equal(patchCount, 1)
  assert.equal(first.isFeedbackPending('fb-1'), true)

  // 卸载面板并重新打开同一课程：仍感知 fb-1 处理中，不可重复发起 PATCH
  first.reset()
  const reopened = createManager({
    pendingStore: store,
    listFeedback: async () => {
      refreshedOnReopened += 1
      return refreshedOnReopened === 1 ? makeList([f1], { pendingTotal: 1 }) : makeList([], { pendingTotal: 0 })
    },
    handleFeedback: async () => {
      patchCount += 1
      return inFlightPatch.promise
    },
  }).manager
  await reopened.loadCourse('course-1')
  assert.equal(reopened.isFeedbackPending('fb-1'), true)
  assert.equal(await reopened.markHandled(f1), false)
  assert.equal(patchCount, 1)

  // 旧请求完成后，重开面板立即解除锁、移除已处理行并刷新对齐
  inFlightPatch.resolve({
    feedbackId: 'fb-1',
    status: 'handled',
    handledBy: 'teacher1',
    handledAt: '2026-12-29T09:10:00Z',
  })
  await firstRun
  await Promise.resolve()
  await Promise.resolve()
  assert.equal(reopened.isFeedbackPending('fb-1'), false)
  assert.deepEqual(reopened.items.value, [])
  assert.equal(reopened.pendingTotal.value, 0)

  // 退登清仓：旧会话在途 PATCH 完成后绝不污染新会话
  const oldPatch = Promise.withResolvers()
  const beforeLogout = createManager({
    pendingStore: store,
    listFeedback: async () => makeList([f1], { pendingTotal: 1 }),
    handleFeedback: () => oldPatch.promise,
  }).manager
  await beforeLogout.loadCourse('course-1')
  const pendingBeforeLogout = beforeLogout.markHandled(f1)
  beforeLogout.reset()
  store.clear()

  const nextUser = createManager({
    pendingStore: store,
    listFeedback: async () => makeList([f1], { pendingTotal: 1 }),
  }).manager
  await nextUser.loadCourse('course-1')
  assert.equal(nextUser.isFeedbackPending('fb-1'), false)
  oldPatch.resolve({
    feedbackId: 'fb-1',
    status: 'handled',
    handledBy: 'old-user',
    handledAt: '2026-12-29T09:20:00Z',
  })
  await pendingBeforeLogout
  assert.deepEqual(nextUser.items.value.map((item) => item.feedbackId), ['fb-1'])
  assert.equal(nextUser.pendingTotal.value, 1)
})

test('分页尾页清空自动回退上一页，以及 401/403/404/ORIGIN_FORBIDDEN 处理边界', async () => {
  const fPage2 = makeFeedback('fb-p2')
  const fPage1 = makeFeedback('fb-p1')
  const requestedPages = []

  let handledP2 = false
  const { manager } = createManager({
    pageSize: 1,
    listFeedback: async (_courseId, query) => {
      requestedPages.push(query.page)
      if (!handledP2) {
        if (query.page === 2) {
          return makeList([fPage2], { page: 2, pageSize: 1, total: 2, pendingTotal: 2 })
        }
        return makeList([fPage1], { page: 1, pageSize: 1, total: 2, pendingTotal: 2 })
      }
      return makeList([fPage1], { page: 1, pageSize: 1, total: 1, pendingTotal: 1 })
    },
    handleFeedback: async (_courseId, feedbackId) => {
      handledP2 = true
      return {
        feedbackId,
        status: 'handled',
        handledBy: 'assistant1',
        handledAt: '2026-12-29T08:30:00Z',
      }
    },
  })

  await manager.loadCourse('course-1')
  assert.equal(await manager.goToPage(2), true)
  assert.equal(manager.page.value, 2)
  assert.equal(await manager.markHandled(fPage2), true)
  assert.equal(manager.page.value, 1)
  assert.deepEqual(manager.items.value.map((item) => item.feedbackId), ['fb-p1'])

  // 403 FORBIDDEN 触发 accessDenied 并清除受限数据；ORIGIN_FORBIDDEN 不触发撤权回调
  const deniedCase = createManager({
    listFeedback: async () => makeList([fPage1], { pendingTotal: 1 }),
    handleFeedback: async () => { throw new ApiError(403, 'ORIGIN_FORBIDDEN') },
  })
  await deniedCase.manager.loadCourse('course-1')
  await deniedCase.manager.markHandled(fPage1)
  assert.equal(deniedCase.callbacks.denied, 0)
  assert.equal(deniedCase.manager.actionError.value, 'handle:ORIGIN_FORBIDDEN')

  const forbiddenCase = createManager({
    listFeedback: async () => { throw new ApiError(403, 'FORBIDDEN') },
  })
  await forbiddenCase.manager.loadCourse('course-1')
  assert.equal(forbiddenCase.callbacks.denied, 1)
  assert.equal(forbiddenCase.manager.accessDenied.value, true)
  assert.deepEqual(forbiddenCase.manager.items.value, [])

  const expiredCase = createManager({
    listFeedback: async () => { throw new ApiError(401, 'AUTH_REQUIRED') },
  })
  await expiredCase.manager.loadCourse('course-1')
  assert.equal(expiredCase.callbacks.expired, 1)

  const missingCase = createManager({
    listFeedback: async () => makeList([fPage1], { pendingTotal: 1 }),
    handleFeedback: async () => { throw new ApiError(404, 'FEEDBACK_NOT_FOUND') },
  })
  await missingCase.manager.loadCourse('course-1')
  await missingCase.manager.markHandled(fPage1)
  assert.equal(missingCase.manager.actionError.value, 'handle:FEEDBACK_NOT_FOUND')
})

test('P1 回归：筛选或翻页加载在途时立即清空旧行并拒绝操作，不把旧筛选行带入新视图', async () => {
  const fA = makeFeedback('fb-a')
  const fB = makeFeedback('fb-b')
  const store = createFeedbackPendingStore()
  const handledLoad = Promise.withResolvers()
  const nextHandledLoad = Promise.withResolvers()
  let patchCount = 0
  let getCount = 0

  const { manager } = createManager({
    pendingStore: store,
    listFeedback: (_courseId, query) => {
      getCount += 1
      if (getCount === 1) return Promise.resolve(makeList([fA, fB], { pendingTotal: 2 }))
      if (query.status === 'handled' && getCount === 2) return handledLoad.promise
      return nextHandledLoad.promise
    },
    handleFeedback: async (_courseId, feedbackId) => {
      patchCount += 1
      return { feedbackId, status: 'handled', handledBy: 'ta', handledAt: '2026-12-29T09:00:00Z' }
    },
  })

  await manager.loadCourse('course-1')
  assert.equal(manager.items.value.length, 2)

  // 切换到 handled，GET 尚在途：旧 pending 行立即清空，loadedQuery 置空，行内操作被阻断
  const switching = manager.setStatusFilter('handled')
  assert.equal(manager.loading.value, true)
  assert.deepEqual(manager.items.value, [])
  assert.equal(manager.loadedQuery.value, null)
  assert.equal(await manager.markHandled(fA), false)
  assert.equal(patchCount, 0)

  // 即使此时另一实例发来外部 handled 通知且随后刷新 503，也绝不会把旧 pending 行塞入 handled 视图
  store.notify(
    'course-1',
    {
      type: 'handled',
      courseId: 'course-1',
      result: { feedbackId: 'fb-a', status: 'handled', handledBy: 'ta', handledAt: '2026-12-29T09:00:00Z' },
    },
    store.getEpoch(),
  )
  handledLoad.resolve(makeList([]))
  nextHandledLoad.reject(new ApiError(503, 'COURSE_UNAVAILABLE'))
  await switching
  await Promise.resolve()
  await Promise.resolve()
  assert.deepEqual(manager.items.value, [])
  assert.equal(manager.loadError.value, 'load:COURSE_UNAVAILABLE')
})

test('P1 回归：末页唯一 pending 行处理成功 + 刷新 503 不误报空状态，且重试后回退第 1 页', async () => {
  const f1 = makeFeedback('fb-1')
  const f2 = makeFeedback('fb-2')
  const requestedPages = []
  let call = 0

  const { manager } = createManager({
    pageSize: 1,
    listFeedback: async (_courseId, query) => {
      requestedPages.push(query.page)
      call += 1
      if (call === 1) return makeList([f1], { page: 1, pageSize: 1, total: 2, pendingTotal: 2 })
      if (call === 2) return makeList([f2], { page: 2, pageSize: 1, total: 2, pendingTotal: 2 })
      if (call === 3) throw new ApiError(503, 'COURSE_UNAVAILABLE')
      return makeList([f1], { page: 1, pageSize: 1, total: 1, pendingTotal: 1 })
    },
  })

  await manager.loadCourse('course-1')
  await manager.goToPage(2)
  assert.equal(manager.page.value, 2)

  // 处理第 2 页唯一条目后刷新 503
  assert.equal(await manager.markHandled(f2), true)
  assert.deepEqual(manager.items.value, [])
  assert.equal(manager.total.value, 1)
  assert.equal(manager.pendingTotal.value, 1)
  assert.equal(manager.refreshError.value, 'postWriteRefresh:COURSE_UNAVAILABLE')
  assert.equal(manager.isTrulyEmpty.value, false)
  assert.equal(manager.needsSyncAfterEmptiedPage.value, true)
  assert.equal(requestedPages[2], 1)

  // 点击重试刷新：直接请求第 1 页并恢复展示剩余条目
  assert.equal(await manager.retryRefresh(), true)
  assert.equal(manager.page.value, 1)
  assert.deepEqual(manager.items.value.map((item) => item.feedbackId), ['fb-1'])
  assert.equal(manager.refreshError.value, '')
  assert.equal(manager.needsSyncAfterEmptiedPage.value, false)
})

test('P1/P2 回归：404 末页刷新 503 与手动刷新 503 使用中性 refresh 文案，不误报操作已保存', async () => {
  const f1 = makeFeedback('fb-1')
  const f2 = makeFeedback('fb-2')
  let call = 0

  // 1. 手动刷新失败 -> refresh 上下文（不是 postWriteRefresh）
  const manual = createManager({
    listFeedback: async () => {
      call += 1
      if (call === 1) return makeList([f1], { pendingTotal: 1 })
      throw new ApiError(503, 'COURSE_UNAVAILABLE')
    },
  }).manager
  await manual.loadCourse('course-1')
  assert.equal(await manual.refresh(), false)
  assert.equal(manual.refreshError.value, 'refresh:COURSE_UNAVAILABLE')

  // 2. 末页 404 后刷新 503 -> refresh 上下文，不误报空状态，重试后回退第 1 页
  let nfCall = 0
  const notFoundPages = []
  const nf = createManager({
    pageSize: 1,
    listFeedback: async (_courseId, query) => {
      notFoundPages.push(query.page)
      nfCall += 1
      if (nfCall === 1) return makeList([f1], { page: 1, pageSize: 1, total: 2, pendingTotal: 2 })
      if (nfCall === 2) return makeList([f2], { page: 2, pageSize: 1, total: 2, pendingTotal: 2 })
      if (nfCall === 3) throw new ApiError(503, 'COURSE_UNAVAILABLE')
      return makeList([f1], { page: 1, pageSize: 1, total: 1, pendingTotal: 1 })
    },
    handleFeedback: async () => { throw new ApiError(404, 'FEEDBACK_NOT_FOUND') },
  }).manager

  await nf.loadCourse('course-1')
  await nf.goToPage(2)
  assert.equal(await nf.markHandled(f2), false)
  assert.equal(nf.actionError.value, 'handle:FEEDBACK_NOT_FOUND')
  assert.equal(nf.refreshError.value, 'refresh:COURSE_UNAVAILABLE')
  assert.equal(nf.isTrulyEmpty.value, false)
  assert.equal(nf.needsSyncAfterEmptiedPage.value, true)
  assert.equal(notFoundPages[2], 1)

  assert.equal(await nf.retryRefresh(), true)
  assert.equal(nf.page.value, 1)
  assert.deepEqual(nf.items.value.map((item) => item.feedbackId), ['fb-1'])
})

test('并发处理同页多条反馈时 pendingTotal、total 与最终刷新结果保持一致', async () => {
  const f1 = makeFeedback('fb-1')
  const f2 = makeFeedback('fb-2')
  const p1 = Promise.withResolvers()
  const p2 = Promise.withResolvers()
  let refreshAfter1 = Promise.withResolvers()
  let listCount = 0

  const { manager } = createManager({
    listFeedback: () => {
      listCount += 1
      if (listCount === 1) return Promise.resolve(makeList([f1, f2], { pendingTotal: 2 }))
      if (listCount === 2) return refreshAfter1.promise
      return Promise.resolve(makeList([], { pendingTotal: 0 }))
    },
    handleFeedback: (_courseId, feedbackId) => (feedbackId === 'fb-1' ? p1.promise : p2.promise),
  })

  await manager.loadCourse('course-1')
  const run1 = manager.markHandled(f1)
  const run2 = manager.markHandled(f2)

  p1.resolve({ feedbackId: 'fb-1', status: 'handled', handledBy: 'ta1', handledAt: '2026-12-29T09:00:00Z' })
  await Promise.resolve()
  await Promise.resolve()
  assert.deepEqual(manager.items.value.map((item) => item.feedbackId), ['fb-2'])
  assert.equal(manager.pendingTotal.value, 1)

  // 第 2 条在第 1 条后的刷新返回前完成，第 1 条后的旧刷新被中止丢弃
  p2.resolve({ feedbackId: 'fb-2', status: 'handled', handledBy: 'ta1', handledAt: '2026-12-29T09:01:00Z' })
  refreshAfter1.resolve(makeList([f2], { pendingTotal: 1 }))
  await Promise.all([run1, run2])

  assert.deepEqual(manager.items.value, [])
  assert.equal(manager.total.value, 0)
  assert.equal(manager.pendingTotal.value, 0)
  assert.equal(manager.isTrulyEmpty.value, true)
})

test('P2 回归：跨实例处理另一页反馈后，当前页不含该条且刷新 503 时 pendingTotal 置为待同步而非猜测旧值', async () => {
  const store = createFeedbackPendingStore()
  const fPage1 = makeFeedback('fb-p1')
  const fPage2 = makeFeedback('fb-p2')
  let bListCount = 0

  const instanceA = createManager({
    pendingStore: store,
    pageSize: 1,
    listFeedback: async (_courseId, query) => (
      query.page === 2
        ? makeList([fPage2], { page: 2, pageSize: 1, total: 2, pendingTotal: 2 })
        : makeList([fPage1], { page: 1, pageSize: 1, total: 2, pendingTotal: 2 })
    ),
  }).manager

  const instanceB = createManager({
    pendingStore: store,
    pageSize: 1,
    listFeedback: async () => {
      bListCount += 1
      if (bListCount === 1) return makeList([fPage1], { page: 1, pageSize: 1, total: 2, pendingTotal: 2 })
      if (bListCount === 2) throw new ApiError(503, 'COURSE_UNAVAILABLE')
      return makeList([fPage1], { page: 1, pageSize: 1, total: 1, pendingTotal: 1 })
    },
  }).manager

  await instanceA.loadCourse('course-1')
  await instanceA.goToPage(2)
  await instanceB.loadCourse('course-1')
  assert.equal(instanceB.pendingTotal.value, 2)
  assert.equal(instanceB.pendingTotalStale.value, false)

  // A 在第 2 页处理 fb-p2；B 当前在第 1 页不含 fb-p2，且 B 收到事件后的刷新返回 503
  await instanceA.markHandled(fPage2)
  await Promise.resolve()
  await Promise.resolve()
  assert.equal(instanceB.pendingTotal.value, null)
  assert.equal(instanceB.pendingTotalStale.value, true)
  assert.equal(instanceB.refreshError.value, 'postWriteRefresh:COURSE_UNAVAILABLE')

  // B 手动点击重试后与服务端对齐
  assert.equal(await instanceB.retryRefresh(), true)
  assert.equal(instanceB.pendingTotal.value, 1)
  assert.equal(instanceB.pendingTotalStale.value, false)
  assert.equal(instanceB.total.value, 1)
  assert.equal(instanceB.refreshError.value, '')
})

test('P2 回归：接收方已刷新同步后，延迟到达的跨实例 handled 事件不得二次扣减 pendingTotal', async () => {
  const store = createFeedbackPendingStore()
  const fPage1 = makeFeedback('fb-p1')
  const fPage2 = makeFeedback('fb-p2')
  const delayedPatch = Promise.withResolvers()
  let bListCount = 0

  const instanceA = createManager({
    pendingStore: store,
    pageSize: 1,
    listFeedback: async (_courseId, query) => (
      query.page === 2
        ? makeList([fPage2], { page: 2, pageSize: 1, total: 2, pendingTotal: 2 })
        : makeList([fPage1], { page: 1, pageSize: 1, total: 2, pendingTotal: 2 })
    ),
    handleFeedback: () => delayedPatch.promise,
  }).manager

  const instanceB = createManager({
    pendingStore: store,
    pageSize: 1,
    listFeedback: async () => {
      bListCount += 1
      if (bListCount === 1) return makeList([fPage1], { page: 1, pageSize: 1, total: 2, pendingTotal: 2 })
      // 第 2 次 GET 在服务端提交 fb-p2 后执行，已返回最新 pendingTotal=1
      if (bListCount === 2) return makeList([fPage1], { page: 1, pageSize: 1, total: 1, pendingTotal: 1 })
      // 收到 A 的延迟事件后触发的刷新与后续单条处理刷新均返回 503
      if (bListCount === 3 || bListCount === 4) throw new ApiError(503, 'COURSE_UNAVAILABLE')
      return makeList([], { page: 1, pageSize: 1, total: 0, pendingTotal: 0 })
    },
  }).manager

  await instanceA.loadCourse('course-1')
  await instanceA.goToPage(2)
  await instanceB.loadCourse('course-1')

  // A 发起 PATCH（响应延迟），在此期间 B 刷新已同步到 pendingTotal=1
  const aHandle = instanceA.markHandled(fPage2)
  assert.equal(await instanceB.refresh(), true)
  assert.equal(instanceB.pendingTotal.value, 1)
  assert.equal(instanceB.total.value, 1)

  // A 的延迟响应到达并广播 handled；B 事件后刷新 503 -> 必须标记待同步，绝不二次扣减成 0
  delayedPatch.resolve({
    feedbackId: 'fb-p2',
    status: 'handled',
    handledBy: 'assistant1',
    handledAt: '2026-12-29T09:30:00Z',
  })
  await aHandle
  await Promise.resolve()
  await Promise.resolve()
  assert.equal(instanceB.pendingTotal.value, null)
  assert.equal(instanceB.pendingTotalStale.value, true)
  assert.equal(instanceB.total.value, 1)
  assert.deepEqual(instanceB.items.value.map((item) => item.feedbackId), ['fb-p1'])
  assert.equal(instanceB.refreshError.value, 'postWriteRefresh:COURSE_UNAVAILABLE')

  // 在 pendingTotal 已处于待同步状态时继续处理当前页 fb-p1 且刷新 503，pendingTotal 保持待同步不凭空算数字
  assert.equal(await instanceB.markHandled(fPage1), true)
  assert.equal(instanceB.pendingTotal.value, null)
  assert.equal(instanceB.pendingTotalStale.value, true)
  assert.deepEqual(instanceB.items.value, [])
  assert.equal(instanceB.isTrulyEmpty.value, false)

  // 重试刷新成功后恢复精确服务端计数
  assert.equal(await instanceB.retryRefresh(), true)
  assert.equal(instanceB.pendingTotal.value, 0)
  assert.equal(instanceB.pendingTotalStale.value, false)
  assert.equal(instanceB.isTrulyEmpty.value, true)
})

test('P2 回归：单实例 PATCH 在途时翻页拿到新计数，延迟响应不二次扣减；all 视图已含 handled 行时不置待同步', async () => {
  // 1. 单实例在途 PATCH 期间翻页到已同步的第 2 页，随后 PATCH 返回且刷新 503
  const f1 = makeFeedback('fb-1')
  const f2 = makeFeedback('fb-2')
  const delayedPatch = Promise.withResolvers()
  let step = 0
  const single = createManager({
    pageSize: 1,
    listFeedback: async (_courseId, query) => {
      step += 1
      if (step === 1) return makeList([f1], { page: 1, pageSize: 1, total: 2, pendingTotal: 2 })
      if (step === 2 && query.page === 2) return makeList([f2], { page: 2, pageSize: 1, total: 1, pendingTotal: 1 })
      if (step === 3) throw new ApiError(503, 'COURSE_UNAVAILABLE')
      return makeList([f2], { page: 1, pageSize: 1, total: 1, pendingTotal: 1 })
    },
    handleFeedback: () => delayedPatch.promise,
  }).manager

  await single.loadCourse('course-1')
  const inFlight = single.markHandled(f1)
  assert.equal(await single.goToPage(2), true)
  assert.equal(single.pendingTotal.value, 1)

  delayedPatch.resolve({
    feedbackId: 'fb-1',
    status: 'handled',
    handledBy: 'teacher1',
    handledAt: '2026-12-29T09:40:00Z',
  })
  assert.equal(await inFlight, true)
  assert.equal(single.pendingTotal.value, null)
  assert.equal(single.pendingTotalStale.value, true)
  assert.equal(await single.retryRefresh(), true)
  assert.equal(single.pendingTotal.value, 1)
  assert.equal(single.pendingTotalStale.value, false)

  // 2. all 视图已经包含已处理态的 fb-1 时，延迟到达的外部 handled 事件不扣减也不置待同步
  const store = createFeedbackPendingStore()
  const handledF1 = makeFeedback('fb-1', { status: 'handled', handledBy: 'teacher1', handledAt: '2026-12-29T09:40:00Z' })
  let allStep = 0
  const receiver = createManager({
    pendingStore: store,
    listFeedback: async () => {
      allStep += 1
      if (allStep <= 2) return makeList([handledF1, f2], { total: 2, pendingTotal: 1 })
      throw new ApiError(503, 'COURSE_UNAVAILABLE')
    },
  }).manager
  await receiver.loadCourse('course-1')
  await receiver.setStatusFilter('all')
  store.notify(
    'course-1',
    {
      type: 'handled',
      courseId: 'course-1',
      result: { feedbackId: 'fb-1', status: 'handled', handledBy: 'teacher1', handledAt: '2026-12-29T09:40:00Z' },
    },
    store.getEpoch(),
  )
  await Promise.resolve()
  await Promise.resolve()
  assert.equal(receiver.pendingTotal.value, 1)
  assert.equal(receiver.pendingTotalStale.value, false)
  assert.equal(receiver.refreshError.value, 'postWriteRefresh:COURSE_UNAVAILABLE')
})

test('Nit 回归：外部 not_found 事件目标不在当前页且刷新 503 时 pendingTotal 置为待同步，重试后恢复', async () => {
  const store = createFeedbackPendingStore()
  const fPage1 = makeFeedback('fb-p1')
  let step = 0
  const receiver = createManager({
    pendingStore: store,
    pageSize: 1,
    listFeedback: async () => {
      step += 1
      if (step === 1) return makeList([fPage1], { page: 1, pageSize: 1, total: 2, pendingTotal: 2 })
      if (step === 2) throw new ApiError(503, 'COURSE_UNAVAILABLE')
      return makeList([fPage1], { page: 1, pageSize: 1, total: 1, pendingTotal: 1 })
    },
  }).manager

  await receiver.loadCourse('course-1')
  assert.equal(receiver.pendingTotal.value, 2)
  assert.equal(receiver.pendingTotalStale.value, false)

  store.notify(
    'course-1',
    { type: 'not_found', courseId: 'course-1', feedbackId: 'fb-p2', eventId: 9001 },
    store.getEpoch(),
  )
  await Promise.resolve()
  await Promise.resolve()
  assert.equal(receiver.pendingTotal.value, null)
  assert.equal(receiver.pendingTotalStale.value, true)
  assert.equal(receiver.refreshError.value, 'refresh:COURSE_UNAVAILABLE')
  assert.deepEqual(receiver.items.value.map((item) => item.feedbackId), ['fb-p1'])

  assert.equal(await receiver.retryRefresh(), true)
  assert.equal(receiver.pendingTotal.value, 1)
  assert.equal(receiver.pendingTotalStale.value, false)
  assert.equal(receiver.refreshError.value, '')
})

test('Nit 回归：空列表手动刷新 503 保持 lastRefreshReason=manual，不误标为写后更新', async () => {
  let step = 0
  const { manager } = createManager({
    listFeedback: async () => {
      step += 1
      if (step === 1) return makeList([], { total: 0, pendingTotal: 0 })
      throw new ApiError(503, 'COURSE_UNAVAILABLE')
    },
  })

  await manager.loadCourse('course-1')
  assert.equal(manager.isTrulyEmpty.value, true)
  assert.equal(await manager.refresh(), false)
  assert.equal(manager.lastRefreshReason.value, 'manual')
  assert.equal(manager.needsSyncAfterEmptiedPage.value, true)
  assert.equal(manager.refreshError.value, 'refresh:COURSE_UNAVAILABLE')
})

test('PR #125 CR 回归（P2）：在途 refresh GET 遇 PATCH 403/401 时必须失效，延迟 200 不得覆写受限态或回填旧行', async () => {
  const f1 = makeFeedback('fb-1')

  // 1. 403 分支：refresh 挂起 -> markHandled 403 -> 延迟 GET 200 必须被丢弃
  const delayedGet403 = Promise.withResolvers()
  let aborted403 = false
  let step403 = 0
  const case403 = createManager({
    listFeedback: (_courseId, _query, signal) => {
      step403 += 1
      if (step403 === 1) return Promise.resolve(makeList([f1], { pendingTotal: 1 }))
      signal?.addEventListener('abort', () => { aborted403 = true })
      return delayedGet403.promise
    },
    handleFeedback: async () => { throw new ApiError(403, 'FORBIDDEN') },
  })
  await case403.manager.loadCourse('course-1')
  const refresh403 = case403.manager.refresh()
  assert.equal(case403.manager.refreshing.value, true)

  assert.equal(await case403.manager.markHandled(f1), false)
  assert.equal(aborted403, true)
  assert.equal(case403.manager.accessDenied.value, true)
  assert.equal(case403.manager.refreshing.value, false)
  assert.deepEqual(case403.manager.items.value, [])
  assert.equal(case403.callbacks.denied, 1)

  // 即使延迟 GET 忽略 AbortSignal 仍 resolve 200，也不得清空 accessDenied 或回填受限行
  delayedGet403.resolve(makeList([f1], { pendingTotal: 1 }))
  assert.equal(await refresh403, false)
  assert.equal(case403.manager.accessDenied.value, true)
  assert.equal(case403.manager.hasLoaded.value, false)
  assert.deepEqual(case403.manager.items.value, [])
  assert.equal(case403.manager.pendingTotal.value, null)

  // 2. 401 分支：refresh 挂起 -> markHandled 401 -> 延迟 GET 200 同样不得回填
  const delayedGet401 = Promise.withResolvers()
  let aborted401 = false
  let step401 = 0
  const case401 = createManager({
    listFeedback: (_courseId, _query, signal) => {
      step401 += 1
      if (step401 === 1) return Promise.resolve(makeList([f1], { pendingTotal: 1 }))
      signal?.addEventListener('abort', () => { aborted401 = true })
      return delayedGet401.promise
    },
    handleFeedback: async () => { throw new ApiError(401, 'AUTH_REQUIRED') },
  })
  await case401.manager.loadCourse('course-1')
  const refresh401 = case401.manager.refresh()
  assert.equal(await case401.manager.markHandled(f1), false)
  assert.equal(aborted401, true)
  assert.equal(case401.callbacks.expired, 1)
  assert.deepEqual(case401.manager.items.value, [])

  delayedGet401.resolve(makeList([f1], { pendingTotal: 1 }))
  assert.equal(await refresh401, false)
  assert.equal(case401.manager.hasLoaded.value, false)
  assert.deepEqual(case401.manager.items.value, [])
  assert.equal(case401.manager.pendingTotal.value, null)

  // 3. 对称路径：PATCH 在途 -> refresh GET 返回 403 -> 延迟 PATCH 200 与外部事件均不得覆写 accessDenied
  const store = createFeedbackPendingStore()
  const delayedPatch = Promise.withResolvers()
  let mirrorStep = 0
  const mirror = createManager({
    pendingStore: store,
    listFeedback: async () => {
      mirrorStep += 1
      if (mirrorStep === 1) return makeList([f1], { pendingTotal: 1 })
      throw new ApiError(403, 'FORBIDDEN')
    },
    handleFeedback: () => delayedPatch.promise,
  })
  await mirror.manager.loadCourse('course-1')
  const patchInFlight = mirror.manager.markHandled(f1)
  assert.equal(await mirror.manager.refresh(), false)
  assert.equal(mirror.manager.accessDenied.value, true)
  assert.deepEqual(mirror.manager.items.value, [])

  delayedPatch.resolve({
    feedbackId: 'fb-1',
    status: 'handled',
    handledBy: 'teacher1',
    handledAt: '2026-12-29T10:00:00Z',
  })
  await patchInFlight
  store.notify(
    'course-1',
    {
      type: 'handled',
      courseId: 'course-1',
      result: { feedbackId: 'fb-1', status: 'handled', handledBy: 'teacher1', handledAt: '2026-12-29T10:00:00Z' },
      eventId: 9901,
    },
    store.getEpoch(),
  )
  await Promise.resolve()
  assert.equal(mirrorStep, 2)
  assert.equal(mirror.manager.accessDenied.value, true)
  assert.equal(mirror.manager.notice.value, '')
  assert.deepEqual(mirror.manager.items.value, [])
})

test('PR #125 CR 回归（P3）：403 后重试遇 503 须复位 accessDenied，允许在面板内继续重试恢复', async () => {
  const f1 = makeFeedback('fb-1')
  let step = 0
  const { manager } = createManager({
    listFeedback: async () => {
      step += 1
      if (step === 1) throw new ApiError(403, 'FORBIDDEN')
      if (step === 2) throw new ApiError(503, 'COURSE_UNAVAILABLE')
      return makeList([f1], { pendingTotal: 1 })
    },
  })

  // 1. 首次加载 403 -> accessDenied=true
  assert.equal(await manager.loadCourse('course-1'), false)
  assert.equal(manager.accessDenied.value, true)
  assert.equal(manager.loadError.value, 'load:FORBIDDEN')

  // 2. 点击刷新遇 503 -> accessDenied 必须复位为 false，保留面板内重试与筛选入口
  assert.equal(await manager.refresh(), false)
  assert.equal(manager.accessDenied.value, false)
  assert.equal(manager.loadError.value, 'load:COURSE_UNAVAILABLE')
  assert.deepEqual(manager.items.value, [])

  // 3. 点击面板内重试恢复 200
  assert.equal(await manager.refresh(), true)
  assert.equal(manager.accessDenied.value, false)
  assert.equal(manager.loadError.value, '')
  assert.deepEqual(manager.items.value.map((item) => item.feedbackId), ['fb-1'])
  assert.equal(manager.pendingTotal.value, 1)
})
