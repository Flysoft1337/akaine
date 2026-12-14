export interface PlayerStats {
  total_scores: number
  pm_count: number
  fr_count: number
  ex_plus_count: number
}

export interface PlayerSummary {
  user_id: number
  name: string
  user_code: string
  join_date: number
  rating_ptt: number
  ptt_display: string
  is_hide_rating: boolean
  is_profile_public: boolean
  is_self: boolean
  server_rank: number | null
  character_id: number
  character_name: string
  is_char_uncapped: boolean
  b30_avg: number | null
  r10_avg: number | null
  stats: PlayerStats
  active_game_sessions?: number
}

export interface PublicPlayerListItem {
  user_id: number
  name: string
  user_code: string
  rating_ptt: number
  ptt_display: string
  is_hide_rating: boolean
  character_id: number
  is_char_uncapped: boolean
}

export interface ScoreItem {
  rank?: number
  index?: number
  song_id: string
  title: string
  difficulty: number
  difficulty_name: string
  constant: number | null
  score: number
  grade: string
  clear_type: number
  clear_short: string
  rating: number
  pure: number
  shiny: number
  near: number
  miss: number
  time_played: number
}

export interface MeResponse {
  authenticated: boolean
  csrf?: string
  user?: PlayerSummary
}

export class ApiError extends Error {
  status: number
  code: string

  constructor(status: number, code: string, message: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

let currentCsrf = ''

export function setCsrfToken(token: string) {
  currentCsrf = token || ''
}

export function getCsrfToken(): string {
  return currentCsrf
}

async function requestJson<T>(url: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers || {})
  const method = (init.method || 'GET').toUpperCase()
  if (method !== 'GET' && method !== 'HEAD') {
    if (!headers.has('Content-Type') && init.body) {
      headers.set('Content-Type', 'application/json')
    }
    if (currentCsrf) {
      headers.set('X-Portal-CSRF', currentCsrf)
    }
  }
  const resp = await fetch(url, {
    ...init,
    credentials: 'same-origin',
    headers,
  })
  const text = await resp.text()
  let data: any = {}
  try {
    data = text ? JSON.parse(text) : {}
  } catch {
    data = {}
  }
  if (!resp.ok) {
    throw new ApiError(
      resp.status,
      data.error || 'request_failed',
      data.message || `请求失败 (${resp.status})`,
    )
  }
  return data as T
}

export const portalApi = {
  getMe() {
    return requestJson<MeResponse>('/portal/api/me')
  },
  login(username: string, password: string) {
    return requestJson<MeResponse>('/portal/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    })
  },
  logout() {
    return requestJson<{ ok: boolean }>('/portal/api/auth/logout', {
      method: 'POST',
      body: '{}',
    })
  },
  changePassword(current_password: string, new_password: string) {
    return requestJson<{ ok: boolean; csrf: string; kicked_game_sessions: number; message: string }>(
      '/portal/api/account/password',
      {
        method: 'POST',
        body: JSON.stringify({ current_password, new_password }),
      },
    )
  },
  revokeSessions() {
    return requestJson<{ ok: boolean; kicked_game_sessions: number; message: string }>(
      '/portal/api/account/revoke-sessions',
      {
        method: 'POST',
        body: '{}',
      },
    )
  },
  searchPlayers(q: string, limit = 12) {
    const params = new URLSearchParams({ q, limit: String(limit) })
    return requestJson<{ items: PublicPlayerListItem[] }>(`/portal/api/players/search?${params}`)
  },
  getSummary(target: string) {
    return requestJson<{ player: PlayerSummary }>(
      `/portal/api/players/${encodeURIComponent(target)}/summary`,
    )
  },
  getB30(target: string) {
    return requestJson<{
      player_name: string
      is_hide_rating: boolean
      is_self: boolean
      b30_avg: number | null
      r10_avg: number | null
      items: ScoreItem[]
    }>(`/portal/api/players/${encodeURIComponent(target)}/b30`)
  },
  getScores(
    target: string,
    opts: {
      q?: string
      difficulty?: string
      clear?: string
      sort?: string
      order?: string
      limit?: number
      offset?: number
    },
  ) {
    const params = new URLSearchParams()
    if (opts.q) params.set('q', opts.q)
    if (opts.difficulty && opts.difficulty !== 'all') params.set('difficulty', opts.difficulty)
    if (opts.clear && opts.clear !== 'all') params.set('clear', opts.clear)
    if (opts.sort) params.set('sort', opts.sort)
    if (opts.order) params.set('order', opts.order)
    if (opts.limit !== undefined) params.set('limit', String(opts.limit))
    if (opts.offset !== undefined) params.set('offset', String(opts.offset))
    return requestJson<{ items: ScoreItem[]; total: number; limit: number; offset: number }>(
      `/portal/api/players/${encodeURIComponent(target)}/scores?${params}`,
    )
  },
  getRecent(target: string) {
    return requestJson<{ items: ScoreItem[] }>(
      `/portal/api/players/${encodeURIComponent(target)}/recent`,
    )
  },
}

export function jacketUrl(songId: string): string {
  return `/portal/api/assets/jacket/${encodeURIComponent(songId)}`
}

export function charIconUrl(characterId: number, uncapped: boolean): string {
  return `/portal/api/assets/char/${characterId}?uncapped=${uncapped ? 1 : 0}`
}

export function b30RenderUrl(target: string, style: 'wide' | 'vertical', download = false): string {
  const params = new URLSearchParams({ style })
  if (download) params.set('download', '1')
  return `/portal/api/players/${encodeURIComponent(target)}/render/b30?${params}`
}

export function scoreRenderUrl(target: string, songId: string, difficulty: number, download = false): string {
  const params = new URLSearchParams({ song_id: songId, difficulty: String(difficulty) })
  if (download) params.set('download', '1')
  return `/portal/api/players/${encodeURIComponent(target)}/render/score?${params}`
}

export function recentRenderUrl(target: string, index: number, download = false): string {
  const params = new URLSearchParams({ index: String(index) })
  if (download) params.set('download', '1')
  return `/portal/api/players/${encodeURIComponent(target)}/render/recent?${params}`
}

export function formatScore(score: number): string {
  const safe = Number.isFinite(score) ? Math.max(0, Math.floor(score)) : 0
  const s = String(safe).padStart(8, '0')
  return `${s.slice(0, -6)}'${s.slice(-6, -3)}'${s.slice(-3)}`
}

export function formatTime(tsSec: number): string {
  if (!tsSec || tsSec <= 0) return '—'
  const d = new Date(tsSec * 1000)
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  return `${y}-${m}-${day} ${hh}:${mm}`
}
