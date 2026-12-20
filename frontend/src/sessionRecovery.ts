import { computed, ref } from 'vue'

import type { UserIdentity } from './api'

export interface SessionRecoveryOptions {
  currentUser: () => Promise<UserIdentity | null>
  checkHealth: () => Promise<void>
  onAuthenticated?: () => void | Promise<void>
  isLoginPending?: () => boolean
}

export function useSessionRecovery({
  currentUser, checkHealth, onAuthenticated, isLoginPending,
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

  async function restoreSession(): Promise<boolean> {
    const requestId = ++sessionRequestId
    sessionLoading.value = true
    sessionUnavailable.value = false
    error.value = ''
    user.value = null
    try {
      const identity = await currentUser()
      if (requestId !== sessionRequestId) return false
      user.value = identity
      if (identity) await onAuthenticated?.()
      return true
    } catch {
      if (requestId !== sessionRequestId) return false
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

  function signIn(identity: UserIdentity): void {
    sessionRequestId++
    recovering.value = false
    user.value = identity
    error.value = ''
    sessionUnavailable.value = false
    sessionLoading.value = false
  }

  function signOut(message = ''): void {
    sessionRequestId++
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
  }
}
