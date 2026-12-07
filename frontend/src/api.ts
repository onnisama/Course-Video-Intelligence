export interface UserIdentity {
  id: string
  username: string
}

export class ApiError extends Error {
  constructor(public readonly status: number) {
    super(`HTTP ${status}`)
  }
}

async function request(path: string, options?: RequestInit): Promise<Response> {
  const response = await fetch(`/api${path}`, options)
  if (!response.ok) throw new ApiError(response.status)
  return response
}

async function readIdentity(response: Response): Promise<UserIdentity> {
  const payload: unknown = await response.json()
  if (
    typeof payload !== 'object' || payload === null ||
    !('id' in payload) || typeof payload.id !== 'string' ||
    !('username' in payload) || typeof payload.username !== 'string'
  ) throw new Error('无法识别账号响应')
  return { id: payload.id, username: payload.username }
}

export async function login(username: string, password: string): Promise<UserIdentity> {
  return readIdentity(await request('/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  }))
}

export async function currentUser(): Promise<UserIdentity | null> {
  try {
    return await readIdentity(await request('/auth/me'))
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return null
    throw error
  }
}

export async function logout(): Promise<void> {
  await request('/auth/logout', { method: 'POST' })
}

export async function checkHealth(): Promise<void> {
  const data: unknown = await (await request('/health')).json()
  if (typeof data !== 'object' || data === null || !('status' in data) || data.status !== 'ok') {
    throw new Error('服务状态响应不符合约定')
  }
}
