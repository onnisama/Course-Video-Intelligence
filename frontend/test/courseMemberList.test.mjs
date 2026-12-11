import assert from 'node:assert/strict'
import test from 'node:test'

import { useCourseMemberList } from '../src/courseMemberList.ts'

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
