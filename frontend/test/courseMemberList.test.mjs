import assert from 'node:assert/strict'
import test from 'node:test'

import { useCourseMemberList, useCourseMembersManager } from '../src/courseMemberList.ts'

function createMember(userId, role = 'student') {
  return {
    userId,
    username: userId,
    role,
    createdAt: '2026-01-01T00:00:00.000Z',
    updatedAt: '2026-01-01T00:00:00.000Z',
  }
}

function failureMessage(failure) {
  return failure instanceof Error ? failure.message : String(failure)
}

test('授权后的旧刷新不能覆盖撤销后的最新成员列表', async () => {
  const staleAfterGrant = Promise.withResolvers()
  const latestAfterRevoke = Promise.withResolvers()
  const requests = [staleAfterGrant.promise, latestAfterRevoke.promise]
  const state = useCourseMemberList(() => requests.shift(), failureMessage)

  const staleRefresh = state.refreshMembers('course-1')
  const latestRefresh = state.refreshMembers('course-1')

  const teacher = createMember('teacher', 'teacher')
  const granted = createMember('granted')
  const revoked = createMember('revoked')
  const added = createMember('added')

  latestAfterRevoke.resolve([teacher, added])
  assert.equal(await latestRefresh, true)
  assert.deepEqual(state.members.value, [teacher, added])
  assert.equal(state.hasLoaded.value, true)
  assert.equal(state.refreshError.value, '')

  staleAfterGrant.resolve([teacher, granted, revoked, added])
  assert.equal(await staleRefresh, false)
  assert.deepEqual(state.members.value, [teacher, added])
  assert.equal(state.hasLoaded.value, true)
  assert.equal(state.refreshError.value, '')
})

test('较早的刷新失败不能覆盖最新刷新成功后的成员列表', async () => {
  const earlier = Promise.withResolvers()
  const latest = Promise.withResolvers()
  const requests = [earlier.promise, latest.promise]
  const state = useCourseMemberList(() => requests.shift(), failureMessage)

  const earlierRefresh = state.refreshMembers('course-1')
  const latestRefresh = state.refreshMembers('course-1')
  const current = [createMember('teacher', 'teacher'), createMember('student')]

  latest.resolve(current)
  assert.equal(await latestRefresh, true)
  assert.deepEqual(state.members.value, current)
  assert.equal(state.refreshError.value, '')

  earlier.reject(new Error('旧刷新失败'))
  assert.equal(await earlierRefresh, false)
  assert.deepEqual(state.members.value, current)
  assert.equal(state.refreshError.value, '')
})

test('较早的刷新失败不能覆盖最新刷新写入的错误提示', async () => {
  const earlier = Promise.withResolvers()
  const latest = Promise.withResolvers()
  const requests = [earlier.promise, latest.promise]
  const state = useCourseMemberList(() => requests.shift(), failureMessage)

  const earlierRefresh = state.refreshMembers('course-1')
  const latestRefresh = state.refreshMembers('course-1')

  latest.reject(new Error('最新刷新失败'))
  assert.equal(await latestRefresh, false)
  assert.equal(state.refreshError.value, '最新刷新失败')

  earlier.reject(new Error('旧刷新失败'))
  assert.equal(await earlierRefresh, false)
  assert.equal(state.refreshError.value, '最新刷新失败')
  assert.deepEqual(state.members.value, [])
})

test('加载与刷新交叉返回时旧加载不能改写最新状态', async () => {
  const initialLoad = Promise.withResolvers()
  const refresh = Promise.withResolvers()
  const requests = [initialLoad.promise, refresh.promise]
  const state = useCourseMemberList(() => requests.shift(), failureMessage)

  const loading = state.loadMembers('course-1')
  assert.equal(state.loading.value, true)
  const refreshing = state.refreshMembers('course-1')

  const latest = [createMember('teacher', 'teacher'), createMember('student')]
  refresh.resolve(latest)
  assert.equal(await refreshing, true)
  assert.deepEqual(state.members.value, latest)
  assert.equal(state.hasLoaded.value, true)
  assert.equal(state.loading.value, false)
  assert.equal(state.loadError.value, '')
  assert.equal(state.refreshError.value, '')

  initialLoad.resolve([createMember('stale-load')])
  assert.equal(await loading, false)
  assert.deepEqual(state.members.value, latest)
  assert.equal(state.hasLoaded.value, true)
  assert.equal(state.loading.value, false)
  assert.equal(state.loadError.value, '')
  assert.equal(state.refreshError.value, '')
})

test('旧加载失败不能清空最新刷新结果或写入加载错误', async () => {
  const initialLoad = Promise.withResolvers()
  const refresh = Promise.withResolvers()
  const requests = [initialLoad.promise, refresh.promise]
  const state = useCourseMemberList(() => requests.shift(), failureMessage)

  const loading = state.loadMembers('course-1')
  const refreshing = state.refreshMembers('course-1')
  const latest = [createMember('student')]

  refresh.resolve(latest)
  assert.equal(await refreshing, true)

  initialLoad.reject(new Error('旧加载失败'))
  assert.equal(await loading, false)
  assert.deepEqual(state.members.value, latest)
  assert.equal(state.hasLoaded.value, true)
  assert.equal(state.loading.value, false)
  assert.equal(state.loadError.value, '')
  assert.equal(state.refreshError.value, '')
})

test('重复加载时较早的失败不能覆盖最新加载结果', async () => {
  const earlier = Promise.withResolvers()
  const latest = Promise.withResolvers()
  const requests = [earlier.promise, latest.promise]
  const state = useCourseMemberList(() => requests.shift(), failureMessage)

  const earlierLoad = state.loadMembers('course-1')
  const latestLoad = state.loadMembers('course-1')
  const current = [createMember('teacher', 'teacher')]

  latest.resolve(current)
  assert.equal(await latestLoad, true)
  assert.deepEqual(state.members.value, current)
  assert.equal(state.loading.value, false)

  earlier.reject(new Error('旧加载失败'))
  assert.equal(await earlierLoad, false)
  assert.deepEqual(state.members.value, current)
  assert.equal(state.hasLoaded.value, true)
  assert.equal(state.loading.value, false)
  assert.equal(state.loadError.value, '')
})

test('重置后旧的加载与刷新失败都不能写回状态', async () => {
  const load = Promise.withResolvers()
  const refresh = Promise.withResolvers()
  const requests = [load.promise, refresh.promise]
  const state = useCourseMemberList(() => requests.shift(), failureMessage)

  const loading = state.loadMembers('course-1')
  state.resetMembers()
  load.resolve([createMember('stale-load')])
  assert.equal(await loading, false)
  assert.deepEqual(state.members.value, [])
  assert.equal(state.loading.value, false)
  assert.equal(state.hasLoaded.value, false)
  assert.equal(state.loadError.value, '')
  assert.equal(state.refreshError.value, '')

  const refreshing = state.refreshMembers('course-1')
  state.resetMembers()
  refresh.reject(new Error('旧刷新失败'))
  assert.equal(await refreshing, false)
  assert.deepEqual(state.members.value, [])
  assert.equal(state.loading.value, false)
  assert.equal(state.hasLoaded.value, false)
  assert.equal(state.loadError.value, '')
  assert.equal(state.refreshError.value, '')
})

test('重置后旧的刷新成功也不能写回成员列表', async () => {
  const refresh = Promise.withResolvers()
  const state = useCourseMemberList(() => refresh.promise, failureMessage)

  const refreshing = state.refreshMembers('course-1')
  state.resetMembers()
  refresh.resolve([createMember('stale-refresh')])
  assert.equal(await refreshing, false)
  assert.deepEqual(state.members.value, [])
  assert.equal(state.hasLoaded.value, false)
  assert.equal(state.loadError.value, '')
  assert.equal(state.refreshError.value, '')
})

const ROLE_LABELS = {
  teacher: '教师',
  ta: '助教',
  student: '学生',
}

function createManagerDeps(overrides = {}) {
  return {
    listMembers: async () => [],
    lookupAccount: async (_courseId, username) => ({ id: username, username }),
    grantMember: async (_courseId, userId, role) => ({
      member: createMember(userId, role),
      created: false,
    }),
    revokeMember: async () => {},
    formatError: (failure) => failureMessage(failure),
    isUserNotFound: () => false,
    isMemberNotFound: () => false,
    isMemberStaleError: () => false,
    roleLabel: (role) => ROLE_LABELS[role],
    ...overrides,
  }
}

async function waitFor(predicate, message) {
  for (let attempt = 0; attempt < 100; attempt += 1) {
    if (predicate()) return
    await Promise.resolve()
  }
  assert.fail(message)
}

test('撤销 204 后刷新 503 时立即移除成员，并可重新刷新恢复同步', async () => {
  const teacher = createMember('teacher', 'teacher')
  const student = createMember('student')
  const initialList = Promise.withResolvers()
  const failingRefresh = Promise.withResolvers()
  const retryList = Promise.withResolvers()
  const listRequests = [initialList.promise, failingRefresh.promise, retryList.promise]
  let listCallCount = 0
  const grantCalls = []
  const revokeCalls = []

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: () => {
      listCallCount += 1
      return listRequests.shift()
    },
    grantMember: async (...args) => {
      grantCalls.push(args)
      return { member: createMember(args[1], args[2]), created: false }
    },
    revokeMember: async (courseId, userId) => {
      revokeCalls.push([courseId, userId])
    },
  }))

  const loading = manager.loadCourse('course-1')
  initialList.resolve([teacher, student])
  await loading
  assert.deepEqual(manager.members.value, [teacher, student])

  const revoking = manager.revokeMember(student)
  await waitFor(() => listCallCount === 2, '撤销成功后应发起列表刷新')
  assert.deepEqual(manager.members.value, [teacher])
  assert.equal(manager.notice.value, '已撤销 student 的课程权限')

  failingRefresh.reject(new Error('课程服务暂不可用'))
  await revoking

  assert.deepEqual(manager.members.value, [teacher])
  assert.equal(manager.notice.value, '已撤销 student 的课程权限')
  assert.equal(manager.refreshError.value, '课程服务暂不可用')
  assert.equal(manager.memberBusyId.value, null)
  assert.equal(revokeCalls.length, 1)

  await manager.changeRole(student, 'ta')
  assert.equal(grantCalls.length, 0, '已移除的旧行不能触发重新授权')

  const retrying = manager.retryRefresh()
  await waitFor(() => listCallCount === 3, '重新刷新应发起列表请求')
  assert.equal(manager.refreshing.value, true)
  retryList.resolve([teacher])

  assert.equal(await retrying, true)
  assert.equal(manager.refreshError.value, '')
  assert.deepEqual(manager.members.value, [teacher])
  assert.equal(manager.refreshing.value, false)
})

test('延迟的改角色 200 不能覆盖撤销 204 写入的提示与列表', async () => {
  const teacher = createMember('teacher', 'teacher')
  const student = createMember('student')
  const initialList = Promise.withResolvers()
  const revokeRefresh = Promise.withResolvers()
  const listRequests = [initialList.promise, revokeRefresh.promise]
  let listCallCount = 0
  const grantDeferred = Promise.withResolvers()
  const grantCalls = []

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: () => {
      listCallCount += 1
      return listRequests.shift()
    },
    grantMember: (...args) => {
      grantCalls.push(args)
      return grantDeferred.promise
    },
  }))

  const loading = manager.loadCourse('course-1')
  initialList.resolve([teacher, student])
  await loading

  const granting = manager.submitGrant('student', 'ta')
  await waitFor(() => grantCalls.length === 1, '表单应发出授权请求')
  assert.equal(manager.grantLoading.value, true)

  const revoking = manager.revokeMember(student)
  await waitFor(() => listCallCount === 2, '撤销成功后应发起列表刷新')
  revokeRefresh.resolve([teacher])
  await revoking

  assert.deepEqual(manager.members.value, [teacher])
  assert.equal(manager.notice.value, '已撤销 student 的课程权限')
  assert.equal(manager.memberBusyId.value, null)

  grantDeferred.resolve({ member: createMember('student', 'ta'), created: false })
  await granting

  assert.deepEqual(manager.members.value, [teacher])
  assert.equal(manager.notice.value, '已撤销 student 的课程权限')
  assert.equal(manager.actionError.value, '')
  assert.equal(manager.grantLoading.value, false)
  assert.equal(listCallCount, 2, '被丢弃的旧授权响应不能再发起列表刷新')
})

test('撤销后旧授权失败不能覆写已成功的撤销提示', async () => {
  const teacher = createMember('teacher', 'teacher')
  const student = createMember('student')
  const initialList = Promise.withResolvers()
  const revokeRefresh = Promise.withResolvers()
  const listRequests = [initialList.promise, revokeRefresh.promise]
  let listCallCount = 0
  const grantDeferred = Promise.withResolvers()
  const grantCalls = []

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: () => {
      listCallCount += 1
      return listRequests.shift()
    },
    grantMember: (...args) => {
      grantCalls.push(args)
      return grantDeferred.promise
    },
  }))

  const loading = manager.loadCourse('course-1')
  initialList.resolve([teacher, student])
  await loading

  const granting = manager.submitGrant('student', 'ta')
  await waitFor(() => grantCalls.length === 1, '表单应发出授权请求')

  const revoking = manager.revokeMember(student)
  await waitFor(() => listCallCount === 2, '撤销成功后应发起列表刷新')
  revokeRefresh.resolve([teacher])
  await revoking

  grantDeferred.reject(new Error('旧授权失败'))
  await granting

  assert.deepEqual(manager.members.value, [teacher])
  assert.equal(manager.notice.value, '已撤销 student 的课程权限')
  assert.equal(manager.actionError.value, '')
  assert.equal(manager.lookupError.value, '')
  assert.equal(manager.grantLoading.value, false)
})

test('撤销前的旧刷新响应不能把已撤销成员写回列表', async () => {
  const teacher = createMember('teacher', 'teacher')
  const student = createMember('student')
  const initialList = Promise.withResolvers()
  const oldRefresh = Promise.withResolvers()
  const revokeRefresh = Promise.withResolvers()
  const listRequests = [initialList.promise, oldRefresh.promise, revokeRefresh.promise]
  let listCallCount = 0

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: () => {
      listCallCount += 1
      return listRequests.shift()
    },
  }))

  const loading = manager.loadCourse('course-1')
  initialList.resolve([teacher, student])
  await loading

  const oldRefreshing = manager.retryRefresh()
  await waitFor(() => listCallCount === 2, '旧刷新应已发出')
  assert.equal(manager.refreshing.value, true)

  const revoking = manager.revokeMember(student)
  await waitFor(() => listCallCount === 3, '撤销成功后应发起新刷新')
  revokeRefresh.resolve([teacher])
  await revoking
  assert.deepEqual(manager.members.value, [teacher])

  oldRefresh.resolve([teacher, student])
  assert.equal(await oldRefreshing, false)
  assert.deepEqual(manager.members.value, [teacher])
  assert.equal(manager.notice.value, '已撤销 student 的课程权限')
})
