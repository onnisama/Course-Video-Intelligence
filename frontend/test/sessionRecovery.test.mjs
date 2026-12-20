import assert from 'node:assert/strict'
import test from 'node:test'

import { useSessionRecovery } from '../src/sessionRecovery.ts'

const identity = { id: 'user-1', username: 'assistant1' }

test('后端恢复后重新检查会重试会话恢复并清除错误', async () => {
  let available = false
  let userCalls = 0
  let healthCalls = 0
  let authenticated = 0
  const session = useSessionRecovery({
    currentUser: async () => {
      userCalls++
      if (!available) throw new Error('fixture: backend unavailable')
      return identity
    },
    checkHealth: async () => {
      healthCalls++
      if (!available) throw new Error('fixture: backend unavailable')
    },
    onAuthenticated: () => {
      authenticated++
    },
  })

  await Promise.all([session.restoreSession(), session.refreshHealth()])
  assert.equal(session.user.value, null)
  assert.equal(session.sessionUnavailable.value, true)
  assert.match(session.error.value, /暂时无法检查登录状态/)
  assert.equal(session.health.value, 'error')
  assert.equal(session.backendUnavailable.value, true)
  assert.equal(authenticated, 0)

  available = true
  await session.retryBackend()

  assert.equal(userCalls, 2)
  assert.equal(healthCalls, 2)
  assert.deepEqual(session.user.value, identity)
  assert.equal(session.error.value, '')
  assert.equal(session.sessionUnavailable.value, false)
  assert.equal(session.health.value, 'ok')
  assert.equal(session.backendUnavailable.value, false)
  assert.equal(session.sessionLoading.value, false)
  assert.equal(authenticated, 1)
})

test('健康检查恢复但会话仍失败时保留重试入口，后续可再次恢复', async () => {
  let healthAvailable = false
  let userAvailable = false
  let userCalls = 0
  const session = useSessionRecovery({
    currentUser: async () => {
      userCalls++
      if (!userAvailable) throw new Error('fixture: auth unavailable')
      return identity
    },
    checkHealth: async () => {
      if (!healthAvailable) throw new Error('fixture: backend unavailable')
    },
  })

  await Promise.all([session.restoreSession(), session.refreshHealth()])
  await session.retryBackend()
  assert.equal(userCalls, 1)
  assert.equal(session.health.value, 'error')
  assert.equal(session.backendUnavailable.value, true)

  healthAvailable = true
  await session.retryBackend()
  assert.equal(userCalls, 2)
  assert.equal(session.health.value, 'ok')
  assert.equal(session.sessionUnavailable.value, true)
  assert.equal(session.backendUnavailable.value, true)
  assert.match(session.error.value, /暂时无法检查登录状态/)

  userAvailable = true
  await session.retryBackend()
  assert.equal(userCalls, 3)
  assert.deepEqual(session.user.value, identity)
  assert.equal(session.error.value, '')
  assert.equal(session.sessionUnavailable.value, false)
  assert.equal(session.backendUnavailable.value, false)
})

test('登录请求进行中不启动会话重试', async () => {
  let loginPending = true
  let healthCalls = 0
  let userCalls = 0
  const session = useSessionRecovery({
    currentUser: async () => {
      userCalls++
      return identity
    },
    checkHealth: async () => {
      healthCalls++
    },
    isLoginPending: () => loginPending,
  })

  await session.refreshHealth()
  session.signOut()
  assert.equal(healthCalls, 1)
  await session.retryBackend()

  assert.equal(healthCalls, 1)
  assert.equal(userCalls, 0)
  assert.equal(session.recovering.value, false)

  loginPending = false
  await session.retryBackend()
  assert.equal(healthCalls, 2)
})

test('会话重试等待健康检查期间锁定登录，完成后只恢复一次', async () => {
  let healthCalls = 0
  let userCalls = 0
  let available = false
  const healthGate = Promise.withResolvers()
  const session = useSessionRecovery({
    currentUser: async () => {
      userCalls++
      if (!available) throw new Error('fixture: auth unavailable')
      return identity
    },
    checkHealth: async () => {
      healthCalls++
      if (healthCalls === 1) throw new Error('fixture: backend unavailable')
      await healthGate.promise
    },
  })

  await Promise.all([session.restoreSession(), session.refreshHealth()])
  assert.equal(session.sessionUnavailable.value, true)
  available = true

  const retry = session.retryBackend()
  await Promise.resolve()
  assert.equal(healthCalls, 2)
  assert.equal(session.recovering.value, true)
  assert.equal(session.loginBlocked.value, true)
  assert.equal(userCalls, 1)

  healthGate.resolve()
  await retry
  assert.equal(userCalls, 2)
  assert.equal(session.recovering.value, false)
  assert.equal(session.loginBlocked.value, false)
  assert.deepEqual(session.user.value, identity)
})

test('恢复、登录和退出都会推进会话编号', async () => {
  const session = useSessionRecovery({
    currentUser: async () => identity,
    checkHealth: async () => {},
  })
  const initial = session.sessionVersion()
  await session.restoreSession()
  const restored = session.sessionVersion()
  assert.ok(restored > initial)

  session.signIn(identity)
  const signedIn = session.sessionVersion()
  assert.ok(signedIn > restored)

  session.signOut()
  assert.ok(session.sessionVersion() > signedIn)
})
