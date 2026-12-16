<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { useRouter } from 'vue-router'
import { formatScore, formatTime, jacketUrl, portalApi, type ChartCatalogItem, type ChartLeaderboardEntry } from '../api'

const router = useRouter()
const q = ref('')
const difficulty = ref('all')
const minCc = ref<number | ''>('')
const maxCc = ref<number | ''>('')
const page = ref(1)
const perPage = 30
const total = ref(0)
const items = ref<ChartCatalogItem[]>([])
const loading = ref(false)
const errorMsg = ref('')

const modalOpen = ref(false)
const modalLoading = ref(false)
const modalErr = ref('')
const modalChart = ref<{ song_id: string; title: string; difficulty: number; difficulty_name: string; constant: number | null } | null>(null)
const modalRows = ref<ChartLeaderboardEntry[]>([])

let pending: AbortController | undefined
onBeforeUnmount(() => pending?.abort())
let listSeq = 0
let modalSeq = 0

async function loadCharts(newPage = 1) {
  const mySeq = ++listSeq
  pending?.abort()
  pending = new AbortController()
  function show(res: { items: ChartCatalogItem[]; total: number; page: number }) {
    if (mySeq !== listSeq) return
    items.value = res.items
    total.value = res.total
    page.value = res.page
  }
  if (minCc.value !== '' && maxCc.value !== '' && minCc.value > maxCc.value) {
    loading.value = false
    errorMsg.value = '最小定数不能大于最大定数'
    return
  }
  loading.value = true
  errorMsg.value = ''
  try {
    const res = await portalApi.getCharts({
      q: q.value.trim(),
      difficulty: difficulty.value,
      min_cc: String(minCc.value),
      max_cc: String(maxCc.value),
      page: newPage,
      per_page: perPage,
    }, pending.signal, show)
    show(res)
  } catch (err: any) {
    if (mySeq !== listSeq) return
    errorMsg.value = err?.message || '加载曲库失败'
  } finally {
    if (mySeq === listSeq) loading.value = false
  }
}

async function openLeaderboard(songId: string, diff: number) {
  const mySeq = ++modalSeq
  modalOpen.value = true
  modalLoading.value = true
  modalErr.value = ''
  modalRows.value = []
  try {
    const res = await portalApi.getChartLeaderboard(songId, diff)
    if (mySeq !== modalSeq) return
    modalChart.value = res.chart
    modalRows.value = res.items
  } catch (err: any) {
    if (mySeq !== modalSeq) return
    modalErr.value = err?.message || '加载单曲排行失败'
  } finally {
    if (mySeq === modalSeq) modalLoading.value = false
  }
}

function hideImg(e: Event) {
  ;(e.target as HTMLImageElement).style.visibility = 'hidden'
}

onMounted(() => loadCharts(1))
</script>

<template>
  <div style="display: grid; gap: 18px">
    <section class="card">
      <h2 style="margin: 0 0 6px">曲库定数与单曲排行榜</h2>
      <p style="margin: 0 0 14px; color: var(--text-dim); font-size: 0.9rem">
        按曲名、难度或定数筛选曲目，点击任意难度定数徽章可查看本服单曲 Top 50 排行榜。
      </p>

      <form
        class="chart-filters"
        @submit.prevent="loadCharts(1)"
      >
        <input v-model="q" class="input" placeholder="搜索曲名 / song_id" />
        <select v-model="difficulty" class="input" aria-label="难度">
          <option value="all">全部难度</option>
          <option value="0">PST</option>
          <option value="1">PRS</option>
          <option value="2">FTR</option>
          <option value="3">BYD</option>
          <option value="4">ETR</option>
        </select>
        <input v-model="minCc" class="input" type="number" min="0" inputmode="decimal" step="0.1" aria-label="最小定数" placeholder="最小定数" />
        <input v-model="maxCc" class="input" type="number" min="0" inputmode="decimal" step="0.1" aria-label="最大定数" placeholder="最大定数" />
        <button class="btn btn-primary btn-sm" type="submit" :disabled="loading">筛选</button>
      </form>

      <div v-if="errorMsg" class="alert alert-error" style="margin-top: 12px">{{ errorMsg }}</div>
      <LoadingRows v-else-if="loading && !items.length" />
      <div v-else-if="!items.length" style="padding: 24px; text-align: center; color: var(--text-dim)">
        未找到匹配的曲目
      </div>

      <div v-else style="display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 290px), 1fr)); gap: 12px; margin-top: 16px">
        <article
          v-for="ch in items"
          :key="ch.song_id"
          style="display: flex; gap: 12px; padding: 12px; border-radius: 12px; background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)"
        >
          <img
            :src="jacketUrl(ch.song_id)"
            alt=""
            style="width: 64px; height: 64px; border-radius: 8px; object-fit: cover; flex-shrink: 0; background: rgba(255,255,255,0.06)"
            @error="hideImg"
          />
          <div style="min-width: 0; flex: 1">
            <div style="font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis">{{ ch.title }}</div>
            <div style="font-size: 0.78rem; color: var(--text-dim); margin: 2px 0 8px">
              <code>{{ ch.song_id }}</code> · 游玩 {{ ch.play_count }} · PM {{ ch.pm_count }}
            </div>
            <div style="display: flex; gap: 6px; flex-wrap: wrap">
              <button
                v-for="(label, idx) in (['PST', 'PRS', 'FTR', 'BYD', 'ETR'] as const)"
                v-show="([ch.ratings.pst, ch.ratings.prs, ch.ratings.ftr, ch.ratings.byn, ch.ratings.etr])[idx] !== null"
                :key="label"
                class="btn btn-sm"
                type="button"
                style="padding: 2px 8px; font-size: 0.78rem"
                @click="openLeaderboard(ch.song_id, idx)"
              >
                {{ label }} {{ ([ch.ratings.pst, ch.ratings.prs, ch.ratings.ftr, ch.ratings.byn, ch.ratings.etr])[idx]?.toFixed(1) }}
              </button>
            </div>
          </div>
        </article>
      </div>

      <div v-if="!errorMsg && total > perPage" style="display: flex; flex-wrap: wrap; gap: 8px; justify-content: space-between; align-items: center; margin-top: 16px">
        <span style="color: var(--text-dim); font-size: 0.85rem">共 {{ total }} 首 · 第 {{ page }} 页</span>
        <div style="display: flex; gap: 8px">
          <button class="btn btn-sm" type="button" :disabled="page <= 1 || loading" @click="loadCharts(page - 1)">上一页</button>
          <button class="btn btn-sm" type="button" :disabled="page * perPage >= total || loading" @click="loadCharts(page + 1)">下一页</button>
        </div>
      </div>
    </section>

    <div
      v-if="modalOpen"
      style="position: fixed; inset: 0; background: rgba(6,8,18,0.75); z-index: 90; display: flex; align-items: center; justify-content: center; padding: 16px"
      @click.self="modalOpen = false"
    >
      <div class="card" style="width: 100%; max-width: 720px; max-height: 84vh; overflow-y: auto">
        <div style="display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 12px">
          <div>
            <h3 style="margin: 0">
              {{ modalChart ? `${modalChart.title} [${modalChart.difficulty_name}${modalChart.constant ? ' ' + modalChart.constant.toFixed(1) : ''}]` : '单曲排行榜' }}
            </h3>
          </div>
          <button class="btn btn-sm" type="button" @click="modalOpen = false">关闭</button>
        </div>

        <div v-if="modalErr" class="alert alert-error">{{ modalErr }}</div>
        <LoadingRows v-else-if="modalLoading" />
        <div v-else-if="!modalRows.length" style="padding: 20px; text-align: center; color: var(--text-dim)">暂无公开排行成绩</div>
        <table v-else style="width: 100%; border-collapse: collapse">
          <thead>
            <tr style="text-align: left; border-bottom: 1px solid var(--border); color: var(--text-dim); font-size: 0.82rem">
              <th style="padding: 6px">#</th>
              <th style="padding: 6px">玩家</th>
              <th style="padding: 6px">分数</th>
              <th style="padding: 6px">评级 / Clear</th>
              <th style="padding: 6px">P / F / L</th>
              <th style="padding: 6px">时间</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="r in modalRows"
              :key="`${r.rank}-${r.user_code}`"
              style="border-bottom: 1px solid rgba(255,255,255,0.06); cursor: pointer"
              @click="modalOpen = false; router.push({ name: 'player', params: { target: r.user_code } })"
            >
              <td style="padding: 8px 6px; font-weight: 700">#{{ r.rank }}</td>
              <td style="padding: 8px 6px"><strong>{{ r.name }}</strong></td>
              <td style="padding: 8px 6px; font-family: monospace">{{ formatScore(r.score) }}</td>
              <td style="padding: 8px 6px">{{ r.grade }} · {{ r.clear_short }}</td>
              <td style="padding: 8px 6px; font-size: 0.82rem; color: var(--text-dim)">{{ r.pure }} ({{ r.shiny }}) / {{ r.near }} / {{ r.miss }}</td>
              <td style="padding: 8px 6px; font-size: 0.82rem; color: var(--text-dim)">{{ formatTime(r.time_played) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>
