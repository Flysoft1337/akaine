<script setup lang="ts">
import { remember } from "../recent"
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ApiError,
  b50RenderUrl,
  charIconUrl,
  formatScore,
  formatTime,
  jacketUrl,
  portalApi,
  recentRenderUrl,
  scoreRenderUrl,
  type PlayerDetailedStats,
  type PlayerSummary,
  type ScoreItem,
} from '../api'
import PttBadge from '../components/PttBadge.vue'
import PttTrend from '../components/PttTrend.vue'
import ProfileSkeleton from '../components/ProfileSkeleton.vue'
import { authState, clearSession, fetchMe, readMyB50, saveMyB50 } from '../store/auth'
import ScoreCardModal from '../components/ScoreCardModal.vue'

type TabKey = 'b50' | 'scores' | 'recent' | 'stats' | 'b50img'

const route = useRoute()
const router = useRouter()

const target = computed(() => {
  if (route.meta.isMe) return 'me'
  return String(route.params.target || '').trim()
})

const loading = ref(true)
const error = ref('')
const player = ref<PlayerSummary | null>(null)
const activeTab = ref<TabKey>('b50')
const copiedTip = ref('')
const copiedIsError = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | null = null

// B50 state
const b50Items = ref<ScoreItem[]>([])
const b50Loaded = ref(false)
const b50Loading = ref(false)
const b50Error = ref('')
const pictureTheme = ref('classic')
const previewOpened = ref(false)

// All scores state
const scoreRows = ref<ScoreItem[]>([])
const scoreTotal = ref(0)
const scoreLoading = ref(false)
const scoresError = ref('')
const scoreQ = ref('')
const scoreDiff = ref('all')
const scoreClear = ref('all')
const scoreSort = ref('rating')
const scoreOrder = ref('desc')
const scoreOffset = ref(0)
const scoreLimit = 50

// Recent state
const recentItems = ref<ScoreItem[]>([])
const recentLoaded = ref(false)
const recentError = ref('')

// Stats state
const statsData = ref<PlayerDetailedStats | null>(null)
const statsLoaded = ref(false)
const statsError = ref('')
let statsSeq = 0

// B50 image state
const b50Style = ref<'wide' | 'vertical'>('wide')
const b50ImgLoading = ref(false)
const b50ImgFailed = ref(false)
const b50PreviewUrl = ref('')
const previewStale = ref(false)
let previewRequest: AbortController | undefined

// Modal state
const modalOpen = ref(false)
const modalTitle = ref('')
const modalImgUrl = ref('')
const modalDlUrl = ref('')

let summarySeq = 0
let b50Seq = 0
let scoresSeq = 0
let recentSeq = 0

function resetPreview() {
  previewRequest?.abort()
  b50PreviewUrl.value = ''
  previewStale.value = false
  b50ImgFailed.value = false
  b50ImgLoading.value = false
}

async function loadPreview() {
  const profile = player.value
  if (!profile) return
  previewRequest?.abort()
  const controller = new AbortController()
  previewRequest = controller
  const { signal } = controller
  const viewer = authState.user?.user_id
  const style = b50Style.value
  const key = 'arclight.preview.' + style
  const identity = JSON.stringify([pictureTheme.value, viewer, profile.user_id, profile.is_self, profile.is_hide_rating, profile.is_profile_public])
  b50ImgFailed.value = false
  previewStale.value = false
  const headers = new Headers()
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) || 'null')
    if (saved?.identity === identity && Date.now() - saved.time < 15 * 60_000 &&
        saved.src?.startsWith('data:image/jpeg;base64,')) {
      b50PreviewUrl.value = saved.src
      if (saved.etag) headers.set('If-None-Match', saved.etag)
    }
  } catch {
    // Fetch normally if storage is unavailable.
  }
  b50ImgLoading.value = !b50PreviewUrl.value
  try {
    const url = b50RenderUrl(target.value, style) + '&preview=1&theme=' + pictureTheme.value
    const res = await fetch(url, { headers, signal, cache: 'no-store' })
    if (signal.aborted || viewer !== authState.user?.user_id) return
    if ([401, 403, 404].includes(res.status)) {
      b50PreviewUrl.value = ''
      b50ImgFailed.value = true
      if (res.status === 401 && route.meta.isMe) redirectToLogin()
      sessionStorage.removeItem(key)
      return
    }
    if (res.status !== 304) {
      if (!res.ok || !res.headers.get('Content-Type')?.startsWith('image/jpeg')) throw new Error()
      const blob = await res.blob()
      const src = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => resolve(String(reader.result))
        reader.onerror = reject
        reader.readAsDataURL(blob)
      })
      if (signal.aborted || viewer !== authState.user?.user_id) return
      b50PreviewUrl.value = src
    }
    try {
      sessionStorage.setItem(key, JSON.stringify({
        identity, time: Date.now(), src: b50PreviewUrl.value,
        etag: res.headers.get('ETag') || headers.get('If-None-Match'),
      }))
    } catch {
      // A full storage quota must not prevent displaying the image.
    }
  } catch {
    if (signal.aborted) return
    previewStale.value = !!b50PreviewUrl.value
    b50ImgFailed.value = !b50PreviewUrl.value
  } finally {
    if (!signal.aborted) b50ImgLoading.value = false
  }
}

watch(() => authState.user?.user_id, () => {
  resetPreview()
  previewOpened.value = false
})

const b50DownloadUrl = computed(() => b50RenderUrl(target.value, b50Style.value, true) + '&theme=' + pictureTheme.value)

let overview: AbortController | undefined
async function loadSummary() {
  overview?.abort()
  const seq = ++summarySeq
  b50Seq++
  scoresSeq++
  recentSeq++

  loading.value = true
  error.value = ''
  player.value = null
  b50Loaded.value = false
  b50Loading.value = false
  b50Error.value = ''
  recentLoaded.value = false
  recentError.value = ''
  statsData.value = null
  statsLoaded.value = false
  statsError.value = ''
  statsSeq += 1
  scoresError.value = ''
  b50Items.value = []
  recentItems.value = []
  scoreRows.value = []
  scoreTotal.value = 0
  scoreOffset.value = 0
  scoreQ.value = ''
  scoreDiff.value = 'all'
  scoreClear.value = 'all'
  scoreSort.value = 'rating'
  scoreOrder.value = 'desc'
  resetPreview()
  previewOpened.value = false
  modalOpen.value = false
  modalTitle.value = ''
  modalImgUrl.value = ''
  modalDlUrl.value = ''
  copiedTip.value = ''
  copiedIsError.value = false

  if (route.meta.isMe && authState.user) {
    const user = authState.user
    player.value = user
    loading.value = false
    const cached = readMyB50(user.user_id)
    if (cached) {
      b50Items.value = cached
      b50Loaded.value = true
    }
    void loadTabData(activeTab.value)
    if (Date.now() - authState.refreshedAt > 15_000) {
      await fetchMe()
      if (seq !== summarySeq) return
      if (!authState.user) return redirectToLogin()
      if (authState.user.user_id !== user.user_id) return void loadSummary()
      player.value = authState.user
    }
    return
  }

  try {
    overview = new AbortController()
    const show = (res: {player: PlayerSummary; items: ScoreItem[]}) => {
      if (seq !== summarySeq || overview?.signal.aborted) return
      player.value = res.player
      b50Items.value = res.items
      b50Loaded.value = true
      loading.value = false
    }
    const res = await portalApi.getOverview(target.value, overview.signal, show)
    if (seq !== summarySeq || overview.signal.aborted) return
    show(res)
    remember('visited', res.player.name)
    if (activeTab.value !== 'b50') void loadTabData(activeTab.value)
  } catch (err: any) {
    if (seq !== summarySeq) return
    error.value = err?.message || '无法加载玩家主页'
  } finally {
    if (seq === summarySeq) {
      loading.value = false
    }
  }
}

function redirectToLogin() {
  clearSession()
  player.value = null
  void router.replace({ name: 'login', query: { redirect: '/me' } })
}

async function loadB50() {
  if (b50Loading.value) return
  const seq = ++b50Seq
  const owner = route.meta.isMe ? player.value : null
  b50Loading.value = true
  b50Error.value = ''
  try {
    const res = await portalApi.getB50(target.value)
    if (seq !== b50Seq) return
    if (owner) {
      if (authState.user?.user_id !== owner.user_id) return
      if (!res.is_self || res.player_name !== owner.name) {
        await fetchMe()
        if (seq === b50Seq) {
          if (!authState.user || authState.user.name !== res.player_name || !res.is_self) return redirectToLogin()
          void loadSummary()
        }
        return
      }
      saveMyB50(res.items)
    }
    b50Items.value = res.items
    b50Loaded.value = true
  } catch (err: any) {
    if (seq !== b50Seq) return
    if (owner && err instanceof ApiError && err.status === 401) return redirectToLogin()
    b50Error.value = b50Loaded.value ? '刷新失败，当前显示上次的 B50。' : (err?.message || '加载 B50 失败')
  } finally {
    if (seq === b50Seq) b50Loading.value = false
  }
}

async function loadScores(resetPage = false, nextOffset?: number) {
  const seq = ++scoresSeq
  const targetOffset = resetPage ? 0 : (nextOffset !== undefined ? nextOffset : scoreOffset.value)
  scoreLoading.value = true
  scoresError.value = ''
  try {
    const res = await portalApi.getScores(target.value, {
      q: scoreQ.value.trim(),
      difficulty: scoreDiff.value,
      clear: scoreClear.value,
      sort: scoreSort.value,
      order: scoreOrder.value,
      limit: scoreLimit,
      offset: targetOffset,
    })
    if (seq !== scoresSeq) return
    scoreRows.value = res.items
    scoreTotal.value = res.total
    scoreOffset.value = targetOffset
  } catch (err: any) {
    if (seq !== scoresSeq) return
    scoresError.value = err?.message || '查询成绩失败'
  } finally {
    if (seq === scoresSeq) {
      scoreLoading.value = false
    }
  }
}

async function loadRecent() {
  if (recentLoaded.value) return
  const seq = ++recentSeq
  recentError.value = ''
  try {
    const res = await portalApi.getRecent(target.value)
    if (seq !== recentSeq) return
    recentItems.value = res.items
    recentLoaded.value = true
  } catch (err: any) {
    if (seq !== recentSeq) return
    recentError.value = err?.message || '加载最近游玩记录失败'
  }
}

async function loadStats() {
  if (statsLoaded.value) return
  const seq = ++statsSeq
  statsError.value = ''
  try {
    const res = await portalApi.getPlayerStats(target.value)
    if (seq !== statsSeq) return
    statsData.value = res
    statsLoaded.value = true
  } catch (err: any) {
    if (seq !== statsSeq) return
    statsError.value = err?.message || '加载数据分析失败'
  }
}

async function loadTabData(tab: TabKey) {
  if (!player.value) return
  if (tab === 'b50') {
    await loadB50()
  } else if (tab === 'scores') {
    await loadScores(false)
  } else if (tab === 'recent') {
    await loadRecent()
  } else if (tab === 'stats') {
    await loadStats()
  } else if (tab === 'b50img' && !b50ImgLoading.value) {
    previewOpened.value = true
    void loadPreview()
  }
}

function selectTab(tab: TabKey) {
  activeTab.value = tab
  if (tab === 'b50' && b50Loaded.value && !b50Error.value) return
  loadTabData(tab)
}

function switchB50Style(style: 'wide' | 'vertical') {
  if (b50Style.value === style) return
  b50Style.value = style
  resetPreview()
  void loadPreview()
}

function openScoreCard(item: ScoreItem) {
  modalTitle.value = `${item.title} [${item.difficulty_name}]`
  modalImgUrl.value = scoreRenderUrl(target.value, item.song_id, item.difficulty, false)
  modalDlUrl.value = scoreRenderUrl(target.value, item.song_id, item.difficulty, true)
  modalOpen.value = true
}

function openRecentCard(item: ScoreItem) {
  const idx = item.index || 1
  modalTitle.value = `Recent #${idx} · ${item.title} [${item.difficulty_name}]`
  modalImgUrl.value = recentRenderUrl(target.value, idx, false)
  modalDlUrl.value = recentRenderUrl(target.value, idx, true)
  modalOpen.value = true
}

async function copyText(text: string, label: string) {
  if (copyTimer) {
    clearTimeout(copyTimer)
    copyTimer = null
  }
  try {
    await navigator.clipboard.writeText(text)
    copiedIsError.value = false
    copiedTip.value = `${label}已复制`
  } catch {
    copiedIsError.value = true
    copiedTip.value = '复制失败，请手动复制'
  }
  copyTimer = setTimeout(() => {
    copiedTip.value = ''
    copyTimer = null
  }, 2000)
}

onBeforeUnmount(() => {
  overview?.abort()
  previewRequest?.abort()
  summarySeq++
  b50Seq++
  if (copyTimer) {
    clearTimeout(copyTimer)
    copyTimer = null
  }
})

function copyProfileLink() {
  if (!player.value) return
  const url = `${window.location.origin}/u/${player.value.user_code}`
  copyText(url, '主页链接')
}

function hideMissingImage(e: Event) {
  ;(e.target as HTMLImageElement).style.visibility = 'hidden'
}

watch(target, () => {
  loadSummary()
}, { immediate: true })
</script>

<template>
  <div>
    <ProfileSkeleton v-if="loading" />

    <div v-else-if="error" class="card">
      <div class="alert alert-error" style="margin-bottom: 14px">{{ error }}</div>
      <router-link class="btn" to="/">返回公开广场</router-link>
    </div>

    <template v-else-if="player">
      <section class="card" style="margin-bottom: 18px">
        <div class="profile-header" :class="player.decoration?.palette">
          <div class="profile-identity">
            <img
              class="avatar avatar-lg"
              :src="charIconUrl(player.character_id, player.is_char_uncapped)"
              :alt="player.name"
              @error="hideMissingImage"
            />
            <div>
              <h1 class="profile-name">
                <span>{{ player.name }}</span>
                <PttBadge :raw-ptt="player.rating_ptt" :display="player.ptt_display" />
              </h1>
              <p v-if="player.decoration?.bio" style="overflow-wrap:anywhere">{{ player.decoration.bio }}</p>
              <p v-if="player.decoration?.badge">{{ player.decoration.badge }} · {{ player.decoration.badge === 'PM' ? player.stats.pm_count : player.decoration.badge === 'FR' ? player.stats.fr_count : player.stats.ex_plus_count }}</p>
              <router-link v-if="player.is_self" class="btn btn-sm" to="/studio">成绩分析与好友</router-link>
              <div class="profile-sub">
                <button
                  class="btn btn-sm num"
                  type="button"
                  title="点击复制好友码"
                  @click="copyText(player.user_code, '好友码')"
                >
                  ID: {{ player.user_code }}
                </button>
                <span v-if="player.character_name">搭档: {{ player.character_name }}</span>
                <span v-if="player.server_rank" class="num">全服 #{{ player.server_rank }}</span>
                <span v-if="!player.is_profile_public" style="color: var(--warning)">未公开主页（仅自己可见）</span>
              </div>
            </div>
          </div>

          <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center">
            <template v-if="authState.user?.portal_role && (authState.user.portal_role === 'super' || !player.is_self)">
              <a v-for="(label, section) in { profile: '编辑资料', items: '发放物品', scores: '管理成绩', security: '封禁管理' }"
                :key="section" class="btn btn-sm" :href="`/portal/api/admin/web/player/${player.user_id}#${section}`">{{ label }}</a>
            </template>
            <span v-if="copiedTip" :style="{ fontSize: '0.85rem', color: copiedIsError ? 'var(--danger)' : 'var(--success)' }">{{ copiedTip }}</span>
            <button v-if="player.is_profile_public" class="btn btn-sm" type="button" @click="copyProfileLink">
              复制主页链接
            </button>
            <router-link class="btn btn-sm" :to="{ name: 'compare', query: { b: player.user_code } }">
              成绩对比
            </router-link>
            <router-link v-if="player.is_self" class="btn btn-sm btn-primary" to="/settings">
              修改密码 / 安全设置
            </router-link>
          </div>
        </div>

        <div class="profile-stats">
          <div class="stat-box">
            <div class="stat-label">B50 均值</div>
            <div class="stat-value num">{{ player.b50_avg !== null ? player.b50_avg.toFixed(4) : '--' }}</div>
          </div>
          <div class="stat-box">
            <div class="stat-label">B10 均值</div>
            <div class="stat-value num">{{ player.b10_avg !== null ? player.b10_avg.toFixed(4) : '--' }}</div>
          </div>
          <div class="stat-box">
            <div class="stat-label">已记录曲目</div>
            <div class="stat-value num">{{ player.stats.total_scores }}</div>
          </div>
          <div class="stat-box">
            <div class="stat-label">PM 数量</div>
            <div class="stat-value num" style="color: var(--accent-2)">{{ player.stats.pm_count }}</div>
          </div>
          <div class="stat-box">
            <div class="stat-label">FR 数量</div>
            <div class="stat-value num" style="color: var(--accent)">{{ player.stats.fr_count }}</div>
          </div>
          <div class="stat-box">
            <div class="stat-label">EX+ 数量</div>
            <div class="stat-value num" style="color: var(--warning)">{{ player.stats.ex_plus_count }}</div>
          </div>
        </div>
      </section>

      <section class="card">
        <div class="tabs">
          <button class="tab-btn" :class="{ active: activeTab === 'b50' }" type="button" @click="selectTab('b50')">
            B50 列表
          </button>
          <button class="tab-btn" :class="{ active: activeTab === 'scores' }" type="button" @click="selectTab('scores')">
            全部成绩
          </button>
          <button class="tab-btn" :class="{ active: activeTab === 'recent' }" type="button" @click="selectTab('recent')">
            最近游玩
          </button>
          <button class="tab-btn" :class="{ active: activeTab === 'stats' }" type="button" @click="selectTab('stats')">
            数据分析
          </button>
          <button class="tab-btn" :class="{ active: activeTab === 'b50img' }" type="button" @click="selectTab('b50img')">
            B50 生成图
          </button>
        </div>

        <!-- B50 Tab -->
        <div v-if="activeTab === 'b50'">
          <div v-if="b50Error" class="alert alert-error">
            {{ b50Error }} <button type="button" class="btn btn-sm" @click="loadB50">重试</button>
          </div>
          <div v-if="!b50Loaded && b50Loading" class="b50-grid" role="status" aria-label="正在加载 B50">
            <div v-for="i in 6" :key="i" class="skeleton" style="height: 110px"></div>
          </div>
          <div v-else-if="b50Loaded && !b50Items.length" style="color: var(--text-dim)">暂无 B50 成绩记录。</div>
          <template v-else-if="b50Loaded">
            <p style="color: var(--text-dim)">前 10 张谱面计双倍，PTT = (B50 总和 + B10 总和) ÷ 60。</p>
            <div class="b50-grid">
              <div
                v-for="item in b50Items"
                :key="`${item.song_id}-${item.difficulty}`"
                class="score-card"
                @click="openScoreCard(item)"
              >
                <div class="jacket-wrap">
                  <img :src="jacketUrl(item.song_id)" :alt="item.title" loading="lazy" @error="hideMissingImage" />
                  <span class="rank-pill num">#{{ item.rank }}</span>
                </div>
                <div class="score-main">
                  <div class="song-title" :title="item.title">{{ item.title }}</div>
                  <div class="score-number num">
                    {{ formatScore(item.score) }}
                    <span style="font-size: 0.78rem; color: var(--text-dim); margin-left: 4px">{{ item.grade }}</span>
                  </div>
                  <div class="score-meta">
                    <span class="diff-badge" :class="`diff-${item.difficulty}`">
                      {{ item.difficulty_name }} {{ item.constant !== null ? item.constant.toFixed(1) : '?' }}
                    </span>
                    <span class="clear-badge" :class="`clear-${item.clear_short}`">{{ item.clear_short }}</span>
                    <span class="num" style="margin-left: auto">PTT {{ item.rating.toFixed(3) }}</span>
                  </div>
                </div>
              </div>
            </div>

          </template>
        </div>

        <!-- All Scores Tab -->
        <div v-if="activeTab === 'scores'">
          <form class="filter-bar" @submit.prevent="loadScores(true)">
            <input v-model="scoreQ" class="input" type="text" placeholder="搜索曲名或 song_id..." />
            <select v-model="scoreDiff" class="select" @change="loadScores(true)">
              <option value="all">全部难度</option>
              <option value="0">Past</option>
              <option value="1">Present</option>
              <option value="2">Future</option>
              <option value="3">Beyond</option>
              <option value="4">Eternal</option>
            </select>
            <select v-model="scoreClear" class="select" @change="loadScores(true)">
              <option value="all">全部状态</option>
              <option value="pm">PM</option>
              <option value="fr">FR</option>
              <option value="clear">Clear</option>
              <option value="fail">Track Lost</option>
            </select>
            <select v-model="scoreSort" class="select" @change="loadScores(true)">
              <option value="rating">按单曲 PTT</option>
              <option value="score">按分数</option>
              <option value="constant">按定数</option>
              <option value="time">按时间</option>
            </select>
            <button class="btn btn-primary" type="submit">查询</button>
          </form>

          <div v-if="scoresError" class="alert alert-error">{{ scoresError }}</div>
          <div v-else-if="scoreLoading" style="color: var(--text-dim); padding: 14px 0">查询中...</div>
          <div v-else-if="!scoreRows.length" style="color: var(--text-dim); padding: 14px 0">没有匹配的成绩。</div>
          <template v-else>
            <div class="table-wrap">
              <table class="score-table">
                <thead>
                  <tr>
                    <th>曲目</th>
                    <th>难度 / 定数</th>
                    <th>分数</th>
                    <th>状态</th>
                    <th>单曲 PTT</th>
                    <th>P / F / L</th>
                    <th>时间</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="row in scoreRows"
                    :key="`${row.song_id}-${row.difficulty}`"
                    @click="openScoreCard(row)"
                  >
                    <td>{{ row.title }}</td>
                    <td>
                      <span class="diff-badge" :class="`diff-${row.difficulty}`">
                        {{ row.difficulty_name }} {{ row.constant !== null ? row.constant.toFixed(1) : '?' }}
                      </span>
                    </td>
                    <td class="num">
                      <strong>{{ formatScore(row.score) }}</strong>
                      <span style="color: var(--text-dim); font-size: 0.8rem; margin-left: 4px">{{ row.grade }}</span>
                    </td>
                    <td><span class="clear-badge" :class="`clear-${row.clear_short}`">{{ row.clear_short }}</span></td>
                    <td class="num">{{ row.rating.toFixed(3) }}</td>
                    <td class="num" style="color: var(--text-dim)">
                      {{ row.pure }}(+{{ row.shiny }}) / {{ row.near }} / {{ row.miss }}
                    </td>
                    <td class="num" style="color: var(--text-muted); font-size: 0.82rem">
                      {{ formatTime(row.time_played) }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>

            <div style="display: flex; align-items: center; justify-content: space-between; margin-top: 14px">
              <span style="font-size: 0.85rem; color: var(--text-dim)">共 {{ scoreTotal }} 条记录</span>
              <div style="display: flex; gap: 8px">
                <button
                  class="btn btn-sm"
                  type="button"
                  :disabled="scoreOffset <= 0 || scoreLoading"
                  @click="loadScores(false, Math.max(0, scoreOffset - scoreLimit))"
                >
                  上一页
                </button>
                <button
                  class="btn btn-sm"
                  type="button"
                  :disabled="scoreOffset + scoreLimit >= scoreTotal || scoreLoading"
                  @click="loadScores(false, scoreOffset + scoreLimit)"
                >
                  下一页
                </button>
              </div>
            </div>
          </template>
        </div>

        <!-- Recent Tab -->
        <div v-if="activeTab === 'recent'">
          <div v-if="recentError" class="alert alert-error">{{ recentError }}</div>
          <div v-else-if="!recentLoaded" style="color: var(--text-dim)">加载最近游玩记录...</div>
          <div v-else-if="!recentItems.length" style="color: var(--text-dim)">暂无最近游玩记录。</div>
          <div v-else class="table-wrap">
            <table class="score-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>曲目</th>
                  <th>难度 / 定数</th>
                  <th>分数</th>
                  <th>状态</th>
                  <th>单曲 PTT</th>
                  <th>时间</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="row in recentItems"
                  :key="`${row.index}-${row.song_id}-${row.time_played}`"
                  @click="openRecentCard(row)"
                >
                  <td class="num">{{ row.index }}</td>
                  <td>{{ row.title }}</td>
                  <td>
                    <span class="diff-badge" :class="`diff-${row.difficulty}`">
                      {{ row.difficulty_name }} {{ row.constant !== null ? row.constant.toFixed(1) : '?' }}
                    </span>
                  </td>
                  <td class="num">
                    <strong>{{ formatScore(row.score) }}</strong>
                    <span style="color: var(--text-dim); font-size: 0.8rem; margin-left: 4px">{{ row.grade }}</span>
                  </td>
                  <td><span class="clear-badge" :class="`clear-${row.clear_short}`">{{ row.clear_short }}</span></td>
                  <td class="num">{{ row.rating.toFixed(3) }}</td>
                  <td class="num" style="color: var(--text-muted); font-size: 0.82rem">
                    {{ formatTime(row.time_played) }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- Stats Tab -->
        <div v-else-if="activeTab === 'stats'" style="display: grid; gap: 18px">
          <div v-if="statsError" class="alert alert-error">{{ statsError }}</div>
          <div v-else-if="!statsLoaded" style="color: var(--text-dim)">加载数据分析中...</div>
          <template v-else-if="statsData">
            <PttTrend :history="statsData.ptt_history" :hidden="statsData.is_hide_rating" />

            <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(min(260px, 100%), 1fr)); gap: 14px">
              <div style="padding: 14px; border-radius: 12px; background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
                <h3 style="margin: 0 0 10px">评级分布</h3>
                <div style="display: grid; gap: 8px">
                  <div v-for="(cnt, label) in statsData.grade_distribution" :key="label" style="display: flex; align-items: center; gap: 10px; font-size: 0.85rem">
                    <span style="width: 38px; font-weight: 700">{{ label }}</span>
                    <div style="flex: 1; height: 8px; border-radius: 999px; background: rgba(255,255,255,0.08); overflow: hidden">
                      <div
                        style="height: 100%; background: linear-gradient(90deg, #7c5cff, #38bdf8)"
                        :style="{ width: `${Math.min(100, player.stats.total_scores ? (cnt / player.stats.total_scores) * 100 : 0)}%` }"
                      />
                    </div>
                    <span class="num" style="width: 36px; text-align: right">{{ cnt }}</span>
                  </div>
                </div>
              </div>

              <div style="padding: 14px; border-radius: 12px; background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07)">
                <h3 style="margin: 0 0 10px">定数段达成进度</h3>
                <div style="display: grid; gap: 8px">
                  <div v-for="b in statsData.cc_buckets" :key="b.label" style="display: flex; align-items: center; gap: 10px; font-size: 0.85rem">
                    <span style="width: 38px; font-weight: 700">{{ b.label }}</span>
                    <div style="flex: 1; height: 8px; border-radius: 999px; background: rgba(255,255,255,0.08); overflow: hidden">
                      <div
                        style="height: 100%; background: linear-gradient(90deg, #34d399, #60a5fa)"
                        :style="{ width: `${Math.min(100, b.total_charts ? (b.played / b.total_charts) * 100 : 0)}%` }"
                      />
                    </div>
                    <span class="num" style="min-width: 110px; text-align: right; color: var(--text-dim)">
                      {{ b.played }}/{{ b.total_charts }} · PM {{ b.pm }}
                    </span>
                  </div>
                </div>
              </div>
            </div>
          </template>
        </div>

        <!-- B50 Render Tab -->
        <div v-if="previewOpened" v-show="activeTab === 'b50img'">
          <label>图片背景 <select class="input" style="width:auto;margin-bottom:12px" v-model="pictureTheme" @change="resetPreview();loadPreview()">
            <option value="classic">经典</option><option value="ocean">深海</option><option value="plum">绯夜</option>
          </select></label>
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-bottom: 14px">
            <div style="display: flex; gap: 8px">
              <button
                class="btn btn-sm"
                :class="{ 'btn-primary': b50Style === 'wide' }"
                type="button"
                @click="switchB50Style('wide')"
              >
                横版宽图
              </button>
              <button
                class="btn btn-sm"
                :class="{ 'btn-primary': b50Style === 'vertical' }"
                type="button"
                @click="switchB50Style('vertical')"
              >
                竖版长图
              </button>
              <button
                class="btn btn-sm"
                type="button"
                @click="loadPreview()"
              >
                刷新图片
              </button>
            </div>
            <a v-if="!b50ImgFailed" class="btn btn-sm" :href="b50RenderUrl(target, b50Style) + '&theme=' + pictureTheme" target="_blank" rel="noopener">查看原图</a>
            <a v-if="!b50ImgFailed" class="btn btn-sm btn-primary" :href="b50DownloadUrl" download>
              下载原图
            </a>
          </div>

          <div v-if="b50ImgLoading && !b50ImgFailed" style="text-align: center; padding: 36px; color: var(--text-dim)">
            正在加载 B50 图片…
          </div>
          <div v-if="previewStale" style="color: var(--warning)">更新失败，正在显示上次的预览。</div>
          <div v-if="b50ImgFailed" class="alert alert-error">
            B50 图片生成失败（可能该账号暂无足够有效成绩）。
          </div>
          <img
            v-if="b50PreviewUrl && !b50ImgFailed"
            class="render-preview"
            :src="b50PreviewUrl"
            alt="B50 图"
            @load="b50ImgLoading = false"
            @error="b50ImgLoading = false; b50ImgFailed = true"
          />
        </div>
      </section>
    </template>

    <ScoreCardModal
      :open="modalOpen"
      :title="modalTitle"
      :image-url="modalImgUrl"
      :download-url="modalDlUrl"
      @close="modalOpen = false"
    />
  </div>
</template>
