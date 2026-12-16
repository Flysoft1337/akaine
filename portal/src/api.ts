export interface PlayerStats {
  total_scores: number
  pm_count: number
  fr_count: number
  ex_plus_count: number
}

export interface PlayerSummary {
  decoration?: { bio?: string; palette?: string; badge?: string }
  user_id: number
  name: string
  user_code: string
  join_date: number
  rating_ptt: number
  portal_role?: "admin" | "super" | null
  ptt_display: string
  is_hide_rating: boolean
  is_profile_public: boolean
  is_self: boolean
  server_rank: number | null
  character_id: number
  character_name: string
  is_char_uncapped: boolean
  b50_avg: number | null
  b10_avg: number | null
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

export interface LeaderboardItem {
  rank: number
  user_id: number
  name: string
  user_code: string
  rating_ptt: number
  ptt_display: string
  character_id: number
  is_char_uncapped: boolean
  total_scores: number
  pm_count: number
}

export interface ChartCatalogItem {
  song_id: string
  title: string
  ratings: {
    pst: number | null
    prs: number | null
    ftr: number | null
    byn: number | null
    etr: number | null
  }
  play_count: number
  pm_count: number
}

export interface ChartLeaderboardEntry {
  rank: number
  name: string
  user_code: string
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
  character_id: number
  is_char_uncapped: boolean
}

export interface PlayerDetailedStats {
  grade_distribution: Record<string, number>
  cc_buckets: Array<{
    label: string
    played: number
    ex_plus: number
    fr: number
    pm: number
    total_charts: number
  }>
  ptt_history: Array<{ time: number; ptt: number }>
  recent_activity: Array<{ date: string; count: number }>
  is_hide_rating: boolean
}

export interface CompareResult {
  player_a: PlayerSummary
  player_b: PlayerSummary
  summary: {
    shared_count: number
    a_wins: number
    b_wins: number
    ties: number
  }
  shared_scores: Array<{
    song_id: string
    title: string
    difficulty: number
    difficulty_name: string
    constant: number | null
    a_score: number
    b_score: number
    delta: number
    a_grade: string
    b_grade: string
    a_clear: string
    b_clear: string
    winner: 'a' | 'b' | 'tie'
  }>
}

export interface LinkPlayRoomItem {
  share_token: string | null
  is_public: boolean
  room_code: string
  state: number
  player_count: number
  max_players: number
  song_idx: number | null
  players: Array<{ name: string; is_host: boolean }>
}

export interface PresentInboxItem {
  present_id: string
  description: string
  expire_ts: number
  expired: boolean
  items: Array<{ item_id: string; type: string; amount: number }>
}

export interface GameSessionItem {
  token_id: string
  ip: string
  device: string
  login_time: number
}

export interface OwnedCharacterItem {
  character_id: number
  name: string
  level: number
  is_uncapped: boolean
  is_selected: boolean
  is_favorite: boolean
}

export interface FriendItem {
  user_id: number
  name: string
  user_code: string
  character_id: number
  is_char_uncapped: boolean
  rating_ptt: number | null
  ptt_display: string | null
  is_mutual: boolean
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

type Snapshot = { time: number; tag: string; value: unknown }
const snapshots = new Map<string, Snapshot>()
let generation = 0
export function resetSnapshots() {
  generation++
  snapshots.clear()
}

export async function requestJson<T>(url: string, init: RequestInit = {}, preview?: (value: T) => void): Promise<T> {
  const epoch = generation
  const cached = preview && snapshots.get(url)
  if (cached && Date.now() - cached.time < 20000) preview?.(cached.value as T)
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
  if (cached?.tag) headers.set('If-None-Match', cached.tag)
  const attempts = method === 'GET' && !url.endsWith('/linkplay/rooms') ? 2 : 1
  let resp!: Response
  let text = ''
  for (let attempt = 1; attempt <= attempts; attempt++) {
    const controller = new AbortController()
    const abort = () => controller.abort()
    const timer = setTimeout(abort, method === 'GET' ? 10000 : 30000)
    init.signal?.addEventListener('abort', abort)
    try {
      init.signal?.throwIfAborted()
      const endpoint = cached ? url.replace('/leaderboard?', '/leaderboard/live?') : url
      resp = await fetch(endpoint, { ...init, signal: controller.signal, credentials: 'same-origin', headers })
      if (resp.status === 304 && cached) {
        cached.time = Date.now()
        return cached.value as T
      }
      text = await resp.text()
      if (![502, 503, 504].includes(resp.status) || attempt === attempts) break
    } catch (err) {
      if (init.signal?.aborted) throw err
      if (attempt === attempts) throw new Error(controller.signal.aborted ? '请求超时，请重试' : '网络连接失败，请重试')
    } finally {
      clearTimeout(timer)
      init.signal?.removeEventListener('abort', abort)
    }
    await new Promise(resolve => setTimeout(resolve, 350))
  }
  let data: any = {}
  try {
    data = text ? JSON.parse(text) : {}
  } catch {
    if (resp.ok) throw new Error('服务器返回格式异常')
    data = {}
  }
  if (!resp.ok) {
    if (cached && resp.status < 500) snapshots.delete(url)
    throw new ApiError(
      resp.status,
      data.error || 'request_failed',
      data.message || `请求失败 (${resp.status})`,
    )
  }
  if (method !== 'GET') resetSnapshots()
  if (preview && epoch === generation && !init.signal?.aborted && !data.is_self) {
    snapshots.delete(url)
    if (snapshots.size >= 24) snapshots.delete(snapshots.keys().next().value!)
    snapshots.set(url, { time: Date.now(), tag: resp.headers.get('etag') || '', value: data })
  }
  return data as T
}

export const portalApi = {
  getMe() {
    return requestJson<MeResponse>('/portal/api/me', { cache: 'no-store', signal: AbortSignal.timeout(10000) })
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
  searchPlayers(q: string, limit = 12, signal?: AbortSignal) {
    const params = new URLSearchParams({ q, limit: String(limit) })
    return requestJson<{ items: PublicPlayerListItem[] }>(`/portal/api/players/search?${params}`, { signal })
  },
  getOverview(target: string, signal: AbortSignal, preview: (data: {player: PlayerSummary; items: ScoreItem[]}) => void) {
    return requestJson(`/portal/api/players/${encodeURIComponent(target)}/b50?overview=1`, { signal }, preview)
  },
  getSettings() {
    return requestJson<{
      user: PlayerSummary
      characters: { items: OwnedCharacterItem[]; favorite_character: number }
      friends: { items: FriendItem[]; max_friend: number }
      presents: { items: PresentInboxItem[] }
      sessions: { items: GameSessionItem[] }
    }>('/portal/api/account/settings')
  },
  getSummary(target: string) {
    return requestJson<{ player: PlayerSummary }>(
      `/portal/api/players/${encodeURIComponent(target)}/summary`,
    )
  },
  getB50(target: string) {
    return requestJson<{
      player_name: string
      is_hide_rating: boolean
      is_self: boolean
      b50_avg: number | null
      b10_avg: number | null
      items: ScoreItem[]
    }>(`/portal/api/players/${encodeURIComponent(target)}/b50`)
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
  getLeaderboard(limit = 50, offset = 0, signal?: AbortSignal, preview?: (r: { items: LeaderboardItem[]; total: number; offset: number }) => void) {
    const params = new URLSearchParams({ limit: String(limit), offset: String(offset) })
    return requestJson<{ items: LeaderboardItem[]; total: number; limit: number; offset: number }>(
      `/portal/api/leaderboard?${params}`, { signal }, preview,
    )
  },
  getCharts(opts: { q?: string; difficulty?: string; min_cc?: string; max_cc?: string; page?: number; per_page?: number }, signal?: AbortSignal, preview?: (r: { items: ChartCatalogItem[]; total: number; page: number }) => void) {
    const params = new URLSearchParams()
    if (opts.q) params.set('q', opts.q)
    if (opts.difficulty && opts.difficulty !== 'all') params.set('difficulty', opts.difficulty)
    if (opts.min_cc) params.set('min_cc', opts.min_cc)
    if (opts.max_cc) params.set('max_cc', opts.max_cc)
    if (opts.page) params.set('page', String(opts.page))
    if (opts.per_page) params.set('per_page', String(opts.per_page))
    return requestJson<{ items: ChartCatalogItem[]; total: number; page: number; per_page: number }>(
      `/portal/api/charts?${params}`, { signal }, preview,
    )
  },
  getChartLeaderboard(songId: string, difficulty: number) {
    return requestJson<{
      chart: { song_id: string; title: string; difficulty: number; difficulty_name: string; constant: number | null }
      items: ChartLeaderboardEntry[]
    }>(`/portal/api/charts/${encodeURIComponent(songId)}/${difficulty}/leaderboard`)
  },
  getPlayerStats(target: string) {
    return requestJson<PlayerDetailedStats>(
      `/portal/api/players/${encodeURIComponent(target)}/stats`,
    )
  },
  comparePlayers(a: string, b: string) {
    const params = new URLSearchParams({ a, b })
    return requestJson<CompareResult>(`/portal/api/compare?${params}`)
  },
  getLinkPlayRooms(signal?: AbortSignal) {
    return requestJson<{ status: string; display_host: string; rooms: LinkPlayRoomItem[] }>(
      '/portal/api/linkplay/rooms',
      { signal },
    )
  },
  redeemCode(code: string) {
    return requestJson<{ ok: boolean; code: string; items: Array<{ item_id: string; type: string; amount: number }>; mailbox_fragments: number }>(
      '/portal/api/account/redeem',
      { method: 'POST', body: JSON.stringify({ code }) },
    )
  },
  getMyPresents() {
    return requestJson<{ items: PresentInboxItem[] }>('/portal/api/account/presents')
  },
  getMySessions() {
    return requestJson<{ items: GameSessionItem[] }>('/portal/api/account/sessions')
  },
  revokeGameSession(token_id: string) {
    return requestJson<{ ok: boolean }>('/portal/api/account/sessions/revoke', {
      method: 'POST',
      body: JSON.stringify({ token_id }),
    })
  },
  getMyCharacters() {
    return requestJson<{ items: OwnedCharacterItem[]; favorite_character: number; character_id: number }>(
      '/portal/api/account/characters',
    )
  },
  updateMyProfile(payload: { is_profile_public?: boolean; is_hide_rating?: boolean; favorite_character?: number }) {
    return requestJson<{ ok: boolean; user: PlayerSummary | null }>('/portal/api/account/profile', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },
  getMyFriends() {
    return requestJson<{ items: FriendItem[]; max_friend: number }>('/portal/api/account/friends')
  },
  addFriend(friend_code: string) {
    return requestJson<{ ok: boolean; friend: { user_id: number; name: string; user_code: string } }>(
      '/portal/api/account/friends/add',
      { method: 'POST', body: JSON.stringify({ friend_code }) },
    )
  },
  removeFriend(user_id: number) {
    return requestJson<{ ok: boolean }>('/portal/api/account/friends/remove', {
      method: 'POST',
      body: JSON.stringify({ user_id }),
    })
  },
}

export function jacketUrl(songId: string): string {
  return `/portal/api/assets/jacket/${encodeURIComponent(songId)}`
}

export function charIconUrl(characterId: number, uncapped: boolean): string {
  return `/portal/api/assets/char/${characterId}?uncapped=${uncapped ? 1 : 0}`
}

export function b50RenderUrl(target: string, style: 'wide' | 'vertical', download = false): string {
  const params = new URLSearchParams({ style })
  if (download) params.set('download', '1')
  return `/portal/api/players/${encodeURIComponent(target)}/render/b50?${params}`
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
