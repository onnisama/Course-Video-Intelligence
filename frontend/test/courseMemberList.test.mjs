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

test('同一成员改角色延迟发送到服务端时阻止并发撤销，待改角色完成后再撤销并保持服务端与列表已移除', async () => {
  const teacher = createMember('teacher', 'teacher')
  const student = createMember('student', 'student')
  const serverMembers = new Map([
    ['teacher', teacher],
    ['student', student],
  ])
  const serverOrder = []
  const grantSendGate = Promise.withResolvers()
  let grantEntered = false
  let revokeCalls = 0

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: async () => [...serverMembers.values()],
    grantMember: async (_courseId, userId, role) => {
      grantEntered = true
      await grantSendGate.promise
      serverOrder.push(`POST:${userId}:${role}`)
      const existed = serverMembers.has(userId)
      const next = createMember(userId, role)
      serverMembers.set(userId, next)
      return { member: next, created: !existed }
    },
    revokeMember: async (_courseId, userId) => {
      revokeCalls += 1
      serverOrder.push(`DELETE:${userId}`)
      serverMembers.delete(userId)
    },
  }))

  await manager.loadCourse('course-1')
  assert.deepEqual(manager.members.value, [teacher, student])

  // 即使该行已展开确认撤销，表单对同一成员发起改角色时也应立即锁定该成员并收起确认态。
  manager.confirmingRevokeId.value = 'student'
  const granting = manager.submitGrant('student', 'ta')
  await waitFor(() => grantEntered, '表单应发起延迟到达服务端的改角色请求')
  assert.equal(manager.grantLoading.value, true)
  assert.equal(manager.isMemberPending(student), true)
  assert.equal(manager.confirmingRevokeId.value, null)

  // 在改角色请求到达服务端并完成前，同一成员的行内撤销与改角色都必须被互斥阻止。
  await manager.revokeMember(student)
  await manager.changeRole(student, 'ta')
  assert.equal(revokeCalls, 0, '改角色未完成前绝不能发出同一成员的 DELETE 请求')
  assert.deepEqual(serverOrder, [])
  assert.equal(manager.actionError.value, '该成员正在处理中，请稍后重试。')
  assert.equal(serverMembers.get('student')?.role, 'student')

  // 放行延迟的 POST，服务端先完成改角色（200），前端更新并解除互斥锁。
  grantSendGate.resolve()
  await granting
  assert.equal(manager.grantLoading.value, false)
  assert.equal(manager.isMemberPending(student), false)
  assert.equal(manager.actionError.value, '')
  assert.equal(manager.notice.value, '已将 student 调整为助教权限')
  assert.equal(manager.members.value.find((m) => m.userId === 'student')?.role, 'ta')
  assert.equal(serverMembers.get('student')?.role, 'ta')

  // 改角色完成后再撤销，DELETE 严格晚于 POST 到达服务端，列表和服务端均保持已移除。
  const promotedStudent = manager.members.value.find((m) => m.userId === 'student')
  await manager.revokeMember(promotedStudent)
  assert.equal(revokeCalls, 1)
  assert.deepEqual(serverOrder, ['POST:student:ta', 'DELETE:student'])
  assert.equal(serverMembers.has('student'), false, '服务端必须保持该成员已移除，不能被旧 POST 重新授权')
  assert.deepEqual(manager.members.value, [teacher])
  assert.equal(manager.notice.value, '已撤销 student 的课程权限')
  assert.equal(manager.actionError.value, '')
})

test('表单在 lookup 阶段即锁定同一成员，表单授予失败释放锁后可正常撤销', async () => {
  const teacher = createMember('teacher', 'teacher')
  const student = createMember('student', 'student')
  const serverMembers = new Map([
    ['teacher', teacher],
    ['student', student],
  ])
  const lookupDeferred = Promise.withResolvers()
  let lookupCalls = 0
  let grantCalls = 0
  let revokeCalls = 0

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: async () => [...serverMembers.values()],
    lookupAccount: () => {
      lookupCalls += 1
      return lookupDeferred.promise
    },
    grantMember: async () => {
      grantCalls += 1
      throw new Error('课程服务暂不可用')
    },
    revokeMember: async (_courseId, userId) => {
      revokeCalls += 1
      serverMembers.delete(userId)
    },
  }))

  await manager.loadCourse('course-1')

  const granting = manager.submitGrant('student', 'ta')
  await waitFor(() => lookupCalls === 1, '表单应进入 lookup 阶段')
  assert.equal(manager.isMemberPending(student), true)

  // lookup 尚未返回时尝试撤销同一成员，同样必须被互斥拦截。
  await manager.revokeMember(student)
  assert.equal(revokeCalls, 0, 'lookup 阶段也不能对同一成员发出 DELETE 请求')
  assert.equal(manager.actionError.value, '该成员正在处理中，请稍后重试。')

  // lookup 完成后 POST 失败，锁必须正确释放。
  lookupDeferred.resolve({ id: 'student', username: 'student' })
  await granting
  assert.equal(grantCalls, 1)
  assert.equal(manager.grantLoading.value, false)
  assert.equal(manager.isMemberPending(student), false)
  assert.equal(manager.actionError.value, '课程服务暂不可用')

  // 失败解锁后，用户可正常撤销该成员。
  await manager.revokeMember(student)
  assert.equal(revokeCalls, 1)
  assert.equal(serverMembers.has('student'), false)
  assert.deepEqual(manager.members.value, [teacher])
  assert.equal(manager.notice.value, '已撤销 student 的课程权限')
  assert.equal(manager.actionError.value, '')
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

function createCodedError(code, message = code) {
  return Object.assign(new Error(message), { code })
}

test('upsertMember 保持后端一致排序、就地替换既有成员并使旧刷新失效', async () => {
  const staleRefresh = Promise.withResolvers()
  const state = useCourseMemberList(() => staleRefresh.promise, failureMessage)

  const teacher = { ...createMember('u-teacher', 'teacher'), username: 'teacher', createdAt: '2026-01-01T00:00:00.000Z' }
  const ta1 = { ...createMember('u-ta-1', 'ta'), username: 'ta-alpha', createdAt: '2026-01-01T00:01:00.000Z' }
  const studentB = { ...createMember('u-stu-b', 'student'), username: 'student-b', createdAt: '2026-01-01T00:02:00.000Z' }

  const refreshing = state.refreshMembers('course-1')
  state.upsertMember(studentB)
  state.upsertMember(teacher)
  state.upsertMember(ta1)

  const ta2SameTime = { ...createMember('u-ta-2', 'ta'), username: 'ta-beta', createdAt: '2026-01-01T00:01:00.000Z' }
  const studentA = { ...createMember('u-stu-a', 'student'), username: 'student-a', createdAt: '2026-01-01T00:02:00.000Z' }
  state.upsertMember(ta2SameTime)
  state.upsertMember(studentA)

  assert.deepEqual(
    state.members.value.map((item) => item.userId),
    ['u-teacher', 'u-ta-1', 'u-ta-2', 'u-stu-a', 'u-stu-b'],
  )

  const promotedStudentB = { ...studentB, role: 'ta', updatedAt: '2026-01-01T00:05:00.000Z' }
  state.upsertMember(promotedStudentB)
  assert.equal(state.members.value.at(-1)?.role, 'ta')
  assert.equal(state.members.value.length, 5)

  staleRefresh.resolve([teacher])
  assert.equal(await refreshing, false)
  assert.equal(state.members.value.length, 5)
})

test('跨成员并发写：表单授予 alice（慢）与行内撤销 bob（快）互不阻塞', async () => {
  const teacher = createMember('teacher', 'teacher')
  const bob = createMember('bob', 'student')
  const alice = createMember('alice', 'ta')

  const initialList = Promise.withResolvers()
  const afterBobRevoke = Promise.withResolvers()
  const afterAliceGrant = Promise.withResolvers()
  const listRequests = [initialList.promise, afterBobRevoke.promise, afterAliceGrant.promise]
  let listCallCount = 0

  const aliceGrantDeferred = Promise.withResolvers()
  let grantCallCount = 0

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: () => {
      listCallCount += 1
      return listRequests.shift()
    },
    grantMember: () => {
      grantCallCount += 1
      return aliceGrantDeferred.promise
    },
    revokeMember: async () => {},
  }))

  const loading = manager.loadCourse('course-1')
  initialList.resolve([teacher, bob])
  await loading

  manager.accountName.value = 'alice'
  const grantingAlice = manager.submitGrant('alice', 'ta')
  await waitFor(() => grantCallCount === 1, '应发出 alice 授予请求')
  assert.equal(manager.grantLoading.value, true)

  const revokingBob = manager.revokeMember(bob)
  await waitFor(() => listCallCount === 2, '撤销 bob 后应先发起刷新')
  afterBobRevoke.resolve([teacher])
  await revokingBob

  assert.deepEqual(manager.members.value, [teacher])
  assert.equal(manager.notice.value, '已撤销 bob 的课程权限')

  aliceGrantDeferred.resolve({ member: alice, created: true })
  await waitFor(() => listCallCount === 3, 'alice 授予成功后仍应触发列表刷新')
  assert.deepEqual(manager.members.value, [teacher, alice])
  assert.equal(manager.accountName.value, '')
  assert.equal(manager.lookupResult.value, null)
  assert.equal(manager.notice.value, '已为 alice 授予助教权限')

  afterAliceGrant.resolve([teacher, alice])
  await grantingAlice
  assert.equal(manager.grantLoading.value, false)
  assert.equal(manager.actionError.value, '')

  // 失败分支：bob 快速撤销成功后，alice 慢授予失败也不能被 bob 吞掉错误
  const bob2 = createMember('bob2', 'student')
  const list2 = Promise.withResolvers()
  const afterBob2Revoke = Promise.withResolvers()
  const aliceFailDeferred = Promise.withResolvers()
  let aliceGrantCalls = 0
  const managerFail = useCourseMembersManager(createManagerDeps({
    listMembers: (() => {
      const queue = [list2.promise, afterBob2Revoke.promise]
      return () => queue.shift()
    })(),
    grantMember: () => {
      aliceGrantCalls += 1
      return aliceFailDeferred.promise
    },
    revokeMember: async () => {},
  }))
  const load2 = managerFail.loadCourse('course-1')
  list2.resolve([teacher, bob2])
  await load2

  const aliceFailGrant = managerFail.submitGrant('alice', 'student')
  await waitFor(() => aliceGrantCalls === 1, '应发出 alice 授予请求')

  const revokeBob2 = managerFail.revokeMember(bob2)
  afterBob2Revoke.resolve([teacher])
  await revokeBob2

  aliceFailDeferred.reject(new Error('alice 授予失败'))
  await aliceFailGrant

  assert.deepEqual(managerFail.members.value, [teacher])
  assert.equal(managerFail.actionError.value, 'alice 授予失败')
  assert.equal(managerFail.grantLoading.value, false)
})

test('行内撤销延迟发送到服务端时阻止底部表单对同一成员发起授予或改角色', async () => {
  const teacher = createMember('teacher', 'teacher')
  const student = createMember('student', 'student')
  const serverMembers = new Map([
    ['teacher', teacher],
    ['student', student],
  ])
  const serverOrder = []
  const revokeSendGate = Promise.withResolvers()
  let revokeEntered = false
  let lookupCalls = 0
  let grantCalls = 0

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: async () => [...serverMembers.values()],
    lookupAccount: async (_courseId, username) => {
      lookupCalls += 1
      return { id: username, username }
    },
    grantMember: async (_courseId, userId, role) => {
      grantCalls += 1
      serverOrder.push(`POST:${userId}:${role}`)
      const existed = serverMembers.has(userId)
      const next = createMember(userId, role)
      serverMembers.set(userId, next)
      return { member: next, created: !existed }
    },
    revokeMember: async (_courseId, userId) => {
      revokeEntered = true
      await revokeSendGate.promise
      serverOrder.push(`DELETE:${userId}`)
      serverMembers.delete(userId)
    },
  }))

  await manager.loadCourse('course-1')

  const revoking = manager.revokeMember(student)
  await waitFor(() => revokeEntered, '行内应发出延迟到达服务端的撤销请求')
  assert.equal(manager.isMemberPending(student), true)

  // 撤销进行中，底部表单不能对同一成员发起 lookup 或 POST。
  await manager.submitGrant('student', 'ta')
  assert.equal(lookupCalls, 0, '同成员撤销进行中时不应发起表单 lookup')
  assert.equal(grantCalls, 0, '同成员撤销进行中时不应发起表单 POST')
  assert.equal(manager.actionError.value, '该成员正在处理中，请稍后重试。')

  revokeSendGate.resolve()
  await revoking

  assert.deepEqual(serverOrder, ['DELETE:student'])
  assert.equal(serverMembers.has('student'), false)
  assert.deepEqual(manager.members.value, [teacher])
  assert.equal(manager.notice.value, '已撤销 student 的课程权限')
  assert.equal(manager.actionError.value, '')
  assert.equal(manager.isMemberPending(student), false)
})

test('行内改角色进行中阻止同成员表单提交，且同成员互斥不阻塞其他成员操作', async () => {
  const teacher = createMember('teacher', 'teacher')
  const student = createMember('student', 'student')
  const bob = createMember('bob', 'student')
  const serverMembers = new Map([
    ['teacher', teacher],
    ['student', student],
    ['bob', bob],
  ])
  const changeGate = Promise.withResolvers()
  let changeEntered = false
  let grantCalls = 0

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: async () => [...serverMembers.values()],
    grantMember: async (_courseId, userId, role) => {
      grantCalls += 1
      if (userId === 'student') {
        changeEntered = true
        await changeGate.promise
      }
      const existed = serverMembers.has(userId)
      const next = createMember(userId, role)
      serverMembers.set(userId, next)
      return { member: next, created: !existed }
    },
  }))

  await manager.loadCourse('course-1')

  const changing = manager.changeRole(student, 'ta')
  await waitFor(() => changeEntered, '行内改角色请求应已进入处理')
  assert.equal(manager.isMemberPending(student), true)
  assert.equal(manager.isMemberPending(bob), false)

  // 同一成员的表单提交被阻止，不额外发 POST。
  await manager.submitGrant('student', 'student')
  assert.equal(grantCalls, 1)
  assert.equal(manager.actionError.value, '该成员正在处理中，请稍后重试。')

  // 另一成员 alice 的表单授予不受 student 锁定影响。
  const aliceGrant = manager.submitGrant('alice', 'student')
  await aliceGrant
  assert.equal(grantCalls, 2)
  assert.equal(serverMembers.has('alice'), true)

  changeGate.resolve()
  await changing
  assert.equal(manager.isMemberPending(student), false)
  assert.equal(serverMembers.get('student')?.role, 'ta')
  assert.deepEqual(
    manager.members.value.map((m) => `${m.userId}:${m.role}`),
    ['teacher:teacher', 'student:ta', 'bob:student', 'alice:student'],
  )
})

test('lookupAccount 与并发写操作互相不吞结果与报错，且表单内与授予互斥', async () => {
  const teacher = createMember('teacher', 'teacher')
  const bob = createMember('bob', 'student')

  const initialList = Promise.withResolvers()
  const listRequests = [initialList.promise]
  const lookupDeferred = Promise.withResolvers()
  const revokeDeferred = Promise.withResolvers()
  let lookupCalls = 0
  let grantCalls = 0

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: () => listRequests.shift(),
    lookupAccount: () => {
      lookupCalls += 1
      return lookupDeferred.promise
    },
    grantMember: async () => {
      grantCalls += 1
      return { member: createMember('alice', 'student'), created: true }
    },
    revokeMember: () => revokeDeferred.promise,
  }))

  const loading = manager.loadCourse('course-1')
  initialList.resolve([teacher, bob])
  await loading

  // 1. lookupAccount 与失败的 revokeMember 并发：均保留各自结果与报错
  const looking = manager.lookupAccount('alice')
  assert.equal(manager.lookupLoading.value, true)
  await manager.lookupAccount('alice')
  assert.equal(lookupCalls, 1, 'lookupLoading 期间重复 lookupAccount 应被重入守卫拦截')
  await manager.submitGrant('alice', 'student')
  assert.equal(grantCalls, 0, 'lookupLoading 期间 submitGrant 应被重入守卫拦截')

  const revoking = manager.revokeMember(bob)
  revokeDeferred.reject(new Error('撤销失败'))
  await revoking
  assert.equal(manager.actionError.value, '撤销失败')

  lookupDeferred.resolve({ id: 'alice', username: 'alice' })
  await looking
  assert.equal(lookupCalls, 1)
  assert.deepEqual(manager.lookupResult.value, { id: 'alice', username: 'alice' })
  assert.equal(manager.notice.value, '已找到账号 alice')
  assert.equal(manager.actionError.value, '撤销失败', 'lookupAccount 成功不应吞掉并发写的报错')
  assert.equal(manager.lookupLoading.value, false)

  // 2. lookupAccount 失败与并发 changeRole 成功/失败互不覆盖，且先结束的 lookup 不压制慢写操作
  const lookupFailDeferred = Promise.withResolvers()
  const changeDeferred = Promise.withResolvers()
  const afterChangeList = Promise.withResolvers()
  let listCount2 = 0
  const manager2 = useCourseMembersManager(createManagerDeps({
    listMembers: (() => {
      const q = [Promise.resolve([teacher, bob]), afterChangeList.promise]
      return () => {
        listCount2 += 1
        return q.shift()
      }
    })(),
    lookupAccount: () => lookupFailDeferred.promise,
    grantMember: () => changeDeferred.promise,
  }))
  await manager2.loadCourse('course-1')

  const lookingMissing = manager2.lookupAccount('missing')
  const changingBob = manager2.changeRole(bob, 'ta')

  lookupFailDeferred.reject(new Error('账号不存在'))
  await lookingMissing
  assert.equal(manager2.lookupError.value, '账号不存在')

  const updatedBob = createMember('bob', 'ta')
  changeDeferred.resolve({ member: updatedBob, created: false })
  await waitFor(() => listCount2 === 2, '先结束的 lookup 不应压制在途写操作')
  afterChangeList.resolve([teacher, updatedBob])
  await changingBob

  assert.equal(manager2.members.value[1].role, 'ta')
  assert.equal(manager2.notice.value, '已将 bob 调整为助教权限')
  assert.equal(manager2.lookupError.value, '账号不存在', '行写操作不应抹掉并发查询的报错')
})

test('changeRole 返回 200 但后续刷新返回 503 时立即本地更新角色，并可通过 retryRefresh 恢复', async () => {
  const teacher = createMember('teacher', 'teacher')
  const student = createMember('student', 'student')
  const updated = createMember('student', 'ta')

  const initialList = Promise.withResolvers()
  const failingRefresh = Promise.withResolvers()
  const retryList = Promise.withResolvers()
  const listRequests = [initialList.promise, failingRefresh.promise, retryList.promise]
  let listCallCount = 0

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: () => {
      listCallCount += 1
      return listRequests.shift()
    },
    grantMember: async () => ({ member: updated, created: false }),
  }))

  const loading = manager.loadCourse('course-1')
  initialList.resolve([teacher, student])
  await loading

  const changing = manager.changeRole(student, 'ta')
  await waitFor(() => listCallCount === 2, '改角色成功后应发起列表刷新')
  assert.equal(manager.members.value[1].role, 'ta', '刷新未返回前本地列表已同步为助教')

  failingRefresh.reject(new Error('课程服务暂不可用'))
  await changing

  assert.equal(manager.members.value[1].role, 'ta', '刷新 503 时不能残留旧角色')
  assert.equal(manager.notice.value, '已将 student 调整为助教权限')
  assert.equal(manager.refreshError.value, '课程服务暂不可用')
  assert.equal(manager.memberBusyId.value, null)

  const retrying = manager.retryRefresh()
  retryList.resolve([teacher, updated])
  assert.equal(await retrying, true)
  assert.equal(manager.refreshError.value, '')
  assert.equal(manager.members.value[1].role, 'ta')
})

test('changeRole 遇到 USER_NOT_FOUND 或 CANNOT_MODIFY_TEACHER_ROLE 时触发列表刷新', async () => {
  const teacher = createMember('teacher', 'teacher')
  const disabledStudent = createMember('disabled-student', 'student')
  const promotedUser = createMember('promoted-user', 'student')

  let callIndex = 0
  const listResponses = [
    [teacher, disabledStudent, promotedUser],
    [teacher, promotedUser],
    [teacher, { ...promotedUser, role: 'teacher' }],
  ]

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: async () => listResponses[callIndex++],
    grantMember: async (_courseId, userId) => {
      if (userId === 'disabled-student') {
        throw createCodedError('USER_NOT_FOUND', '账号不存在或已停用')
      }
      throw createCodedError('CANNOT_MODIFY_TEACHER_ROLE', '教师角色受保护')
    },
    isUserNotFound: (failure) => failure?.code === 'USER_NOT_FOUND',
    isMemberNotFound: (failure) => failure?.code === 'MEMBER_NOT_FOUND',
    isMemberStaleError: (failure) => failure?.code === 'MEMBER_NOT_FOUND' || failure?.code === 'CANNOT_MODIFY_TEACHER_ROLE',
  }))

  await manager.loadCourse('course-1')
  assert.equal(manager.members.value.length, 3)

  await manager.changeRole(disabledStudent, 'ta')
  assert.equal(manager.actionError.value, '账号不存在或已停用')
  assert.equal(callIndex, 2)
  assert.deepEqual(manager.members.value.map((m) => m.userId), ['teacher', 'promoted-user'])

  await manager.changeRole(promotedUser, 'ta')
  assert.equal(manager.actionError.value, '教师角色受保护')
  assert.equal(callIndex, 3)
  assert.equal(manager.members.value[1].role, 'teacher')
})

test('命中 lookupResult 缓存后 submitGrant 收到 USER_NOT_FOUND 时清空 lookupResult', async () => {
  const teacher = createMember('teacher', 'teacher')
  let lookupCalls = 0

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: async () => [teacher],
    lookupAccount: async (_courseId, username) => {
      lookupCalls += 1
      return { id: username, username }
    },
    grantMember: async () => {
      throw createCodedError('USER_NOT_FOUND', '账号不存在或已停用')
    },
    isUserNotFound: (failure) => failure?.code === 'USER_NOT_FOUND',
  }))

  await manager.loadCourse('course-1')
  await manager.lookupAccount('alice')
  assert.deepEqual(manager.lookupResult.value, { id: 'alice', username: 'alice' })
  assert.equal(lookupCalls, 1)

  await manager.submitGrant('alice', 'student')
  assert.equal(lookupCalls, 1, '应命中 lookupResult 缓存')
  assert.equal(manager.lookupResult.value, null)
  assert.equal(manager.lookupError.value, '账号不存在或已停用')
  assert.equal(manager.actionError.value, '')
})

test('处于 refreshError 状态时执行 lookupAccount 或校验失败不会清空 refreshError', async () => {
  const teacher = createMember('teacher', 'teacher')
  const student = createMember('student', 'student')
  let listCount = 0

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: async () => {
      listCount += 1
      if (listCount === 1) return [teacher, student]
      if (listCount === 2) throw new Error('课程服务暂不可用')
      return [teacher]
    },
    lookupAccount: async (_courseId, username) => {
      if (username === 'missing') throw new Error('账号不存在')
      return { id: username, username }
    },
  }))

  await manager.loadCourse('course-1')
  await manager.revokeMember(student)
  assert.equal(manager.refreshError.value, '课程服务暂不可用')

  await manager.lookupAccount('alice')
  assert.deepEqual(manager.lookupResult.value, { id: 'alice', username: 'alice' })
  assert.equal(manager.refreshError.value, '课程服务暂不可用')

  await manager.lookupAccount('missing')
  assert.equal(manager.lookupError.value, '账号不存在')
  assert.equal(manager.refreshError.value, '课程服务暂不可用')

  await manager.lookupAccount('   ')
  await manager.submitGrant('   ', 'student')
  assert.equal(manager.refreshError.value, '课程服务暂不可用')

  assert.equal(await manager.retryRefresh(), true)
  assert.equal(manager.refreshError.value, '')
  assert.deepEqual(manager.members.value, [teacher])
})

test('submitGrant 更新成员时清空同行 confirmingRevokeId，且挂起的旧 retryRefresh 不锁死新一轮刷新重试', async () => {
  const teacher = createMember('teacher', 'teacher')
  const student = createMember('student', 'student')
  const alice = createMember('alice', 'student')

  const initialList = Promise.withResolvers()
  const failRefresh1 = Promise.withResolvers()
  const hangingRetry = Promise.withResolvers()
  const failRefresh2 = Promise.withResolvers()
  const secondRetry = Promise.withResolvers()
  const listQueue = [
    initialList.promise,
    failRefresh1.promise,
    hangingRetry.promise,
    failRefresh2.promise,
    secondRetry.promise,
  ]
  let listCallCount = 0

  const manager = useCourseMembersManager(createManagerDeps({
    listMembers: () => {
      listCallCount += 1
      return listQueue.shift()
    },
    grantMember: async (_courseId, userId, role) => ({
      member: createMember(userId, role),
      created: userId === 'alice',
    }),
  }))

  const loading = manager.loadCourse('course-1')
  initialList.resolve([teacher, student])
  await loading

  // 1. 更新 other 时保留 student 的 confirmingRevokeId；更新 student 时清空 confirmingRevokeId
  manager.confirmingRevokeId.value = 'student'
  const grantStudent = manager.submitGrant('student', 'ta')
  await waitFor(() => listCallCount === 2, '应发起刷新 #1')
  assert.equal(manager.confirmingRevokeId.value, null)

  failRefresh1.reject(new Error('课程服务暂不可用 #1'))
  await grantStudent
  assert.equal(manager.refreshError.value, '课程服务暂不可用 #1')

  // 2. 启动挂起的旧 retryRefresh，再执行一轮成功授予但刷新失败的操作
  const hangingRetryPromise = manager.retryRefresh()
  await waitFor(() => listCallCount === 3, '应发起挂起的重试刷新')
  assert.equal(manager.refreshing.value, true)

  manager.confirmingRevokeId.value = 'student'
  const grantAlice = manager.submitGrant('alice', 'student')
  await waitFor(() => listCallCount === 4, '应发起新一轮刷新 #2')
  assert.equal(manager.confirmingRevokeId.value, 'student', '更新其他成员不应清空 student 的确认状态')
  assert.equal(manager.refreshing.value, false, '新一轮刷新应释放旧挂起重试占用的 refreshing 状态')

  failRefresh2.reject(new Error('课程服务暂不可用 #2'))
  await grantAlice
  assert.equal(manager.refreshError.value, '课程服务暂不可用 #2')
  assert.equal(manager.refreshing.value, false)

  // 3. 此时即使旧 retryRefresh 仍未返回，也应能立即点击新一轮 retryRefresh
  const secondRetryPromise = manager.retryRefresh()
  await waitFor(() => listCallCount === 5, '应能再次发起重试刷新')
  assert.equal(manager.refreshing.value, true)
  secondRetry.resolve([teacher, createMember('student', 'ta'), alice])
  assert.equal(await secondRetryPromise, true)
  assert.equal(manager.refreshError.value, '')
  assert.equal(manager.refreshing.value, false)

  // 4. 旧挂起 retryRefresh 最终返回时不能污染最新状态
  hangingRetry.resolve([teacher])
  assert.equal(await hangingRetryPromise, false)
  assert.deepEqual(manager.members.value.map((m) => m.userId), ['teacher', 'student', 'alice'])
  assert.equal(manager.refreshError.value, '')
  assert.equal(manager.refreshing.value, false)
})
