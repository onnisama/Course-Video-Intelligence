import { computed, ref } from 'vue'

import type { UserIdentity } from './api'

export const SESSION_REVISION_KEY = 'coursemind:session-revision'

export function readSessionRevision(): string | null {
  try {
    return window.localStorage.getItem(SESSION_REVISION_KEY)
  } catch {
    return null
  }
}

// Tabs share only a change marker. The account is always read from the server.
export function publishSessionChange(): string | null {
  try {
    const revision = crypto.getRandomValues(new Uint32Array(4)).join('-')
    window.localStorage.setItem(SESSION_REVISION_KEY, revision)
    return revision
  } catch {
    return readSessionRevision()
  }
}

export interface SessionRecoveryOptions {
  currentUser: () => Promise<UserIdentity | null>
  checkHealth: () => Promise<void>
  onAuthenticated?: () => void | Promise<void>
  isLoginPending?: () => boolean
  readRevision?: () => string | null
}

export function useSessionRecovery({
  currentUser, checkHealth, onAuthenticated, isLoginPending, readRevision = readSessionRevision,
}: SessionRecoveryOptions) {
  const user = ref<UserIdentity | null>(null)
  const error = ref('')
  const sessionLoading = ref(true)
  const sessionUnavailable = ref(false)
  const recovering = ref(false)
  const health = ref<'checking' | 'ok' | 'error'>('checking')
  const backendUnavailable = computed(() => health.value === 'error' || sessionUnavailable.value)
  const loginBlocked = computed(() => sessionLoading.value || recovering.value)
  let sessionRequestId = 0
  let sessionRevision = readRevision()

  function isCurrentSession(requestId = sessionRequestId): boolean {
    return requestId === sessionRequestId && sessionRevision === readRevision()
  }

  async function restoreSession(): Promise<boolean> {
    const requestId = ++sessionRequestId
    sessionRevision = readRevision()
    sessionLoading.value = true
    sessionUnavailable.value = false
    error.value = ''
    user.value = null
    try {
      const identity = await currentUser()
      if (!isCurrentSession(requestId)) return false
      user.value = identity
      if (identity) await onAuthenticated?.()
      return true
    } catch {
      if (!isCurrentSession(requestId)) return false
      sessionUnavailable.value = true
      error.value = '暂时无法检查登录状态，请稍后重试。'
      return false
    } finally {
      if (requestId === sessionRequestId) sessionLoading.value = false
    }
  }

  async function refreshHealth(): Promise<void> {
    health.value = 'checking'
    try {
      await checkHealth()
      health.value = 'ok'
    } catch {
      health.value = 'error'
    }
  }

  async function retryBackend(): Promise<void> {
    if (health.value === 'checking' || sessionLoading.value || recovering.value || isLoginPending?.()) return
    recovering.value = true
    try {
      await refreshHealth()
      if (health.value !== 'ok') return
      if (!user.value && sessionUnavailable.value) await restoreSession()
    } finally {
      recovering.value = false
    }
  }

  function signIn(identity: UserIdentity, revision = sessionRevision): void {
    sessionRequestId++
    sessionRevision = revision
    recovering.value = false
    user.value = identity
    error.value = ''
    sessionUnavailable.value = false
    sessionLoading.value = false
  }

  function signOut(message = '', revision = sessionRevision): void {
    sessionRequestId++
    sessionRevision = revision
    recovering.value = false
    user.value = null
    error.value = message
    sessionUnavailable.value = false
    sessionLoading.value = false
  }

  function sessionVersion(): number {
    return sessionRequestId
  }

  return {
    user,
    error,
    sessionLoading,
    sessionUnavailable,
    recovering,
    health,
    backendUnavailable,
    loginBlocked,
    restoreSession,
    refreshHealth,
    retryBackend,
    signIn,
    signOut,
    sessionVersion,
    isCurrentSession,
  }
}
