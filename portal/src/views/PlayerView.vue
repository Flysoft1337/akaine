<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import {
  b30RenderUrl,
  charIconUrl,
  formatScore,
  formatTime,
  jacketUrl,
  portalApi,
  recentRenderUrl,
  scoreRenderUrl,
  type PlayerSummary,
  type ScoreItem,
} from '../api'
import PttBadge from '../components/PttBadge.vue'
import ScoreCardModal from '../components/ScoreCardModal.vue'

type TabKey = 'b30' | 'scores' | 'recent' | 'b30img'

const route = useRoute()

const target = computed(() => {
  if (route.meta.isMe) return 'me'
  return String(route.params.target || '').trim()
})

const loading = ref(true)
const error = ref('')
const player = ref<PlayerSummary | null>(null)
const activeTab = ref<TabKey>('b30')
const copiedTip = ref('')
const copiedIsError = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | null = null

// B30 state
const b30Items = ref<ScoreItem[]>([])
const b30Loaded = ref(false)
const b30Error = ref('')
const showOverflow = ref(false)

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

// B30 image state
const b30Style = ref<'wide' | 'vertical'>('wide')
const b30ImgLoading = ref(false)
const b30ImgFailed = ref(false)
const b30ImgNonce = ref(0)

// Modal state
const modalOpen = ref(false)
const modalTitle = ref('')
const modalImgUrl = ref('')
const modalDlUrl = ref('')

let summarySeq = 0
let b30Seq = 0
let scoresSeq = 0
let recentSeq = 0

const b30PreviewUrl = computed(() => {
  const base = b30RenderUrl(target.value, b30Style.value, false)
  return `${base}&v=${b30ImgNonce.value}`
})

const b30DownloadUrl = computed(() => b30RenderUrl(target.value, b30Style.value, true))

async function loadSummary() {
  const seq = ++summarySeq
  b30Seq++
  scoresSeq++
  recentSeq++

  loading.value = true
  error.value = ''
  player.value = null
  b30Loaded.value = false
  b30Error.value = ''
  recentLoaded.value = false
  recentError.value = ''
  scoresError.value = ''
  b30Items.value = []
  recentItems.value = []
  scoreRows.value = []
  scoreTotal.value = 0
  scoreOffset.value = 0
  scoreQ.value = ''
  scoreDiff.value = 'all'
  scoreClear.value = 'all'
  scoreSort.value = 'rating'
  scoreOrder.value = 'desc'
  showOverflow.value = false
  modalOpen.value = false
  modalTitle.value = ''
  modalImgUrl.value = ''
  modalDlUrl.value = ''
  copiedTip.value = ''
  copiedIsError.value = false

  try {
    const res = await portalApi.getSummary(target.value)
    if (seq !== summarySeq) return
    player.value = res.player
    await loadTabData(activeTab.value)
  } catch (err: any) {
    if (seq !== summarySeq) return
    error.value = err?.message || '无法加载玩家主页'
  } finally {
    if (seq === summarySeq) {
      loading.value = false
    }
  }
}

async function loadB30() {
  if (b30Loaded.value) return
  const seq = ++b30Seq
  b30Error.value = ''
  try {
    const res = await portalApi.getB30(target.value)
    if (seq !== b30Seq) return
    b30Items.value = res.items
    b30Loaded.value = true
  } catch (err: any) {
    if (seq !== b30Seq) return
    b30Error.value = err?.message || '加载 B30 失败'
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

async function loadTabData(tab: TabKey) {
  if (!player.value) return
  if (tab === 'b30') {
    await loadB30()
  } else if (tab === 'scores') {
    await loadScores(false)
  } else if (tab === 'recent') {
    await loadRecent()
  } else if (tab === 'b30img') {
    b30ImgLoading.value = true
    b30ImgFailed.value = false
  }
}

function selectTab(tab: TabKey) {
  activeTab.value = tab
  loadTabData(tab)
}

function switchB30Style(style: 'wide' | 'vertical') {
  if (b30Style.value === style) return
  b30Style.value = style
  b30ImgLoading.value = true
  b30ImgFailed.value = false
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
    <div v-if="loading" class="card" style="text-align: center; padding: 40px; color: var(--text-dim)">
      正在加载玩家数据...
    </div>

    <div v-else-if="error" class="card">
      <div class="alert alert-error" style="margin-bottom: 14px">{{ error }}</div>
      <router-link class="btn" to="/">返回公开广场</router-link>
    </div>

    <template v-else-if="player">
      <section class="card" style="margin-bottom: 18px">
        <div class="profile-header">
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
            <span v-if="copiedTip" :style="{ fontSize: '0.85rem', color: copiedIsError ? 'var(--danger)' : 'var(--success)' }">{{ copiedTip }}</span>
            <button v-if="player.is_profile_public" class="btn btn-sm" type="button" @click="copyProfileLink">
              复制主页链接
            </button>
            <router-link v-if="player.is_self" class="btn btn-sm btn-primary" to="/settings">
              修改密码 / 安全设置
            </router-link>
          </div>
        </div>

        <div class="profile-stats">
          <div class="stat-box">
            <div class="stat-label">B30 均值</div>
            <div class="stat-value num">{{ player.b30_avg !== null ? player.b30_avg.toFixed(4) : '--' }}</div>
          </div>
          <div class="stat-box">
            <div class="stat-label">R10 均值</div>
            <div class="stat-value num">{{ player.r10_avg !== null ? player.r10_avg.toFixed(4) : '--' }}</div>
          </div>
          <div class="stat-box">
            <div class="stat-label">已记录曲目</div>
            <div class="stat-value num">{{ player.stats.total_scores }}</div>
          </div>
          <div class="stat-box">
            <div class="stat-label">PM 数量</div>
            <div class="stat-value num" style="color: #7dd3fc">{{ player.stats.pm_count }}</div>
          </div>
          <div class="stat-box">
            <div class="stat-label">FR 数量</div>
            <div class="stat-value num" style="color: #e9d5ff">{{ player.stats.fr_count }}</div>
          </div>
          <div class="stat-box">
            <div class="stat-label">EX+ 数量</div>
            <div class="stat-value num" style="color: #fcd34d">{{ player.stats.ex_plus_count }}</div>
          </div>
        </div>
      </section>

      <section class="card">
        <div class="tabs">
          <button class="tab-btn" :class="{ active: activeTab === 'b30' }" type="button" @click="selectTab('b30')">
            B30 列表
          </button>
          <button class="tab-btn" :class="{ active: activeTab === 'scores' }" type="button" @click="selectTab('scores')">
            全部成绩
          </button>
          <button class="tab-btn" :class="{ active: activeTab === 'recent' }" type="button" @click="selectTab('recent')">
            最近游玩
          </button>
          <button class="tab-btn" :class="{ active: activeTab === 'b30img' }" type="button" @click="selectTab('b30img')">
            B30 生成图
          </button>
        </div>

        <!-- B30 Tab -->
        <div v-if="activeTab === 'b30'">
          <div v-if="b30Error" class="alert alert-error">{{ b30Error }}</div>
          <div v-else-if="!b30Loaded" style="color: var(--text-dim)">加载 B30 中...</div>
          <div v-else-if="!b30Items.length" style="color: var(--text-dim)">暂无 B30 成绩记录。</div>
          <template v-else>
            <div class="b30-grid">
              <div
                v-for="item in b30Items.slice(0, 30)"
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

            <div v-if="b30Items.length > 30" style="margin-top: 16px">
              <button class="btn btn-sm" type="button" @click="showOverflow = !showOverflow">
                {{ showOverflow ? '收起 #31 ~ #40' : `展开 #31 ~ #${b30Items.length}` }}
              </button>
              <div v-if="showOverflow" class="b30-grid" style="margin-top: 12px">
                <div
                  v-for="item in b30Items.slice(30)"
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
                    <div class="score-number num">{{ formatScore(item.score) }}</div>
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

        <!-- B30 Render Tab -->
        <div v-if="activeTab === 'b30img'">
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-bottom: 14px">
            <div style="display: flex; gap: 8px">
              <button
                class="btn btn-sm"
                :class="{ 'btn-primary': b30Style === 'wide' }"
                type="button"
                @click="switchB30Style('wide')"
              >
                横版宽图
              </button>
              <button
                class="btn btn-sm"
                :class="{ 'btn-primary': b30Style === 'vertical' }"
                type="button"
                @click="switchB30Style('vertical')"
              >
                竖版长图
              </button>
              <button
                class="btn btn-sm"
                type="button"
                @click="b30ImgNonce += 1; b30ImgLoading = true; b30ImgFailed = false"
              >
                刷新图片
              </button>
            </div>
            <a v-if="!b30ImgFailed" class="btn btn-sm btn-primary" :href="b30DownloadUrl" download>
              下载原图
            </a>
          </div>

          <div v-if="b30ImgLoading && !b30ImgFailed" style="text-align: center; padding: 36px; color: var(--text-dim)">
            正在渲染 B30 图片，请稍候...
          </div>
          <div v-if="b30ImgFailed" class="alert alert-error">
            B30 图片生成失败（可能该账号暂无足够有效成绩）。
          </div>
          <img
            v-show="!b30ImgLoading && !b30ImgFailed"
            class="render-preview"
            :src="b30PreviewUrl"
            alt="B30 图"
            @load="b30ImgLoading = false"
            @error="b30ImgLoading = false; b30ImgFailed = true"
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
