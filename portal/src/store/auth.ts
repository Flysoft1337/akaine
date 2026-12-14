import { reactive } from 'vue'
import { ApiError, portalApi, setCsrfToken, type PlayerSummary } from '../api'

export const authState = reactive<{
  loaded: boolean
  loading: boolean
  user: PlayerSummary | null
}>({
  loaded: false,
  loading: false,
  user: null,
})

let inflight: Promise<void> | null = null

export async function ensureAuthLoaded(): Promise<void> {
  if (authState.loaded) return
  if (inflight) return inflight
  inflight = fetchMe().finally(() => {
    inflight = null
  })
  return inflight
}

export async function fetchMe(): Promise<void> {
  authState.loading = true
  try {
    const res = await portalApi.getMe()
    if (res.authenticated && res.user) {
      authState.user = res.user
      setCsrfToken(res.csrf || '')
    } else {
      authState.user = null
      setCsrfToken('')
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) {
      authState.user = null
      setCsrfToken('')
    }
  } finally {
    authState.loaded = true
    authState.loading = false
  }
}

export async function loginUser(username: string, password: string): Promise<PlayerSummary> {
  const res = await portalApi.login(username, password)
  if (!res.authenticated || !res.user) {
    throw new Error('登录状态异常')
  }
  authState.user = res.user
  authState.loaded = true
  setCsrfToken(res.csrf || '')
  return res.user
}

export async function logoutUser(): Promise<void> {
  try {
    await portalApi.logout()
  } finally {
    authState.user = null
    setCsrfToken('')
  }
}
