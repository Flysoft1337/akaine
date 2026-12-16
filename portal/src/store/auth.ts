import { clearRecent } from '../recent'
import { reactive } from 'vue'
import { resetSnapshots, ApiError, portalApi, setCsrfToken, type PlayerSummary, type ScoreItem } from '../api'

export const authState = reactive<{
  loaded: boolean
  loading: boolean
  user: PlayerSummary | null
  refreshedAt: number
}>({
  loaded: false,
  loading: false,
  user: null,
  refreshedAt: 0,
})

const b50Key = 'arclight.my-b50.v1'

export function readMyB50(userId: number): ScoreItem[] | null {
  try {
    const saved = JSON.parse(sessionStorage.getItem(b50Key) || 'null')
    if (saved?.userId === userId && Date.now() - saved.time < 15 * 60_000 && Array.isArray(saved.items)) {
      return saved.items
    }
  } catch {
    // Storage may be disabled in private browsing.
  }
  return null
}

export function saveMyB50(items: ScoreItem[] | null) {
  try {
    if (!items || !authState.user) sessionStorage.removeItem(b50Key)
    else sessionStorage.setItem(b50Key, JSON.stringify({ userId: authState.user.user_id, time: Date.now(), items }))
  } catch {
    // The page also works without storage.
  }
}

export function clearPreviews() {
  resetSnapshots()
  try {
    sessionStorage.removeItem('arclight.preview.wide')
    sessionStorage.removeItem('arclight.preview.vertical')
  } catch {
    // Storage is optional.
  }
}

export function clearSession() {
  if (authState.user) clearRecent()
  authState.user = null
  setCsrfToken('')
  clearPreviews()
  saveMyB50(null)
}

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
  const previous = authState.user
  try {
    const res = await portalApi.getMe()
    if (authState.user !== previous) return
    if (res.authenticated && res.user) {
      authState.user = res.user
      authState.refreshedAt = Date.now()
      setCsrfToken(res.csrf || '')
    } else if (res.authenticated === false) {
      clearSession()
    } else {
      return
    }
    authState.loaded = true
  } catch (err) {
    if (authState.user === previous && err instanceof ApiError && err.status === 401) {
      clearSession()
      authState.loaded = true
    }
  } finally {
    authState.loading = false
  }
}

export async function loginUser(username: string, password: string): Promise<PlayerSummary> {
  const res = await portalApi.login(username, password)
  if (!res.authenticated || !res.user) {
    throw new Error('登录状态异常')
  }
  authState.user = res.user
  authState.refreshedAt = Date.now()
  clearRecent()
  clearPreviews()
  saveMyB50(null)
  authState.loaded = true
  setCsrfToken(res.csrf || '')
  return res.user
}

export async function logoutUser(): Promise<void> {
  try {
    await portalApi.logout()
  } finally {
    clearSession()
  }
}
