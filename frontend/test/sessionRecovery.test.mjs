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
