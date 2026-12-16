<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { useRouter } from 'vue-router'
import { charIconUrl, portalApi, type LeaderboardItem } from '../api'
import PttBadge from '../components/PttBadge.vue'

const router = useRouter()
const items = ref<LeaderboardItem[]>([])
const total = ref(0)
const limit = 50
const offset = ref(0)
const loading = ref(false)
const errorMsg = ref('')
let pending: AbortController | undefined
onBeforeUnmount(() => pending?.abort())
let seq = 0

async function load(newOffset = offset.value) {
  const mySeq = ++seq
  pending?.abort()
  pending = new AbortController()
  function show(res: { items: LeaderboardItem[]; total: number; offset: number }) {
    if (mySeq !== seq) return
    items.value = res.items
    total.value = res.total
    offset.value = res.offset
  }
  loading.value = true
  errorMsg.value = ''
  try {
    const res = await portalApi.getLeaderboard(limit, newOffset, pending.signal, show)
    show(res)
  } catch (err: any) {
    if (mySeq !== seq) return
    errorMsg.value = err?.message || '加载排行榜失败'
  } finally {
    if (mySeq === seq) loading.value = false
  }
}

function goPlayer(code: string) {
  router.push({ name: 'player', params: { target: code } })
}

function hideImg(e: Event) {
  ;(e.target as HTMLImageElement).style.visibility = 'hidden'
}

onMounted(() => load(0))
</script>

<template>
  <div class="stack" style="display: grid; gap: 18px">
    <section class="card">
      <div style="display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap">
        <div>
          <h2 style="margin: 0 0 4px">全服 Potential 排行榜</h2>
          <p style="margin: 0; color: var(--text-dim); font-size: 0.9rem">
            仅展示公开主页且未隐藏 PTT / 世界排名的玩家（共 {{ total }} 位）
          </p>
        </div>
        <button class="btn btn-sm" type="button" :disabled="loading" @click="load(offset)">刷新</button>
      </div>

      <div v-if="errorMsg" class="alert alert-error" style="margin-top: 12px">{{ errorMsg }}</div>
      <LoadingRows v-else-if="loading && !items.length" />
      <div v-else-if="!items.length" style="padding: 28px; text-align: center; color: var(--text-dim)">
        暂无可公开展示的排行玩家
      </div>

      <div v-else class="table-wrap" style="margin-top: 14px; overflow-x: auto">
        <table style="width: 100%; border-collapse: collapse">
          <thead>
            <tr style="text-align: left; border-bottom: 1px solid var(--border); color: var(--text-dim); font-size: 0.85rem">
              <th style="padding: 8px 6px">排名</th>
              <th style="padding: 8px 6px">玩家</th>
              <th style="padding: 8px 6px">好友码</th>
              <th style="padding: 8px 6px">PTT</th>
              <th style="padding: 8px 6px">最佳成绩 / PM</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in items"
              :key="row.user_id"
              style="border-bottom: 1px solid rgba(255,255,255,0.06); cursor: pointer"
              @click="goPlayer(row.user_code)"
            >
              <td style="padding: 10px 6px; font-weight: 700">
                <span :style="row.rank <= 3 ? 'color: var(--warning)' : ''">#{{ row.rank }}</span>
              </td>
              <td style="padding: 10px 6px">
                <div style="display: flex; align-items: center; gap: 10px">
                  <img
                    :src="charIconUrl(row.character_id, row.is_char_uncapped)"
                    alt=""
                    style="width: 34px; height: 34px; border-radius: 50%; object-fit: cover; background: rgba(255,255,255,0.08)"
                    @error="hideImg"
                  />
                  <strong>{{ row.name }}</strong>
                </div>
              </td>
              <td style="padding: 10px 6px"><code>{{ row.user_code }}</code></td>
              <td style="padding: 10px 6px">
                <PttBadge :raw-ptt="row.rating_ptt" :display="row.ptt_display" />
              </td>
              <td style="padding: 10px 6px; color: var(--text-dim)">
                {{ row.total_scores }} / <strong style="color: var(--accent-2)">{{ row.pm_count }}</strong>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="total > limit" style="display: flex; justify-content: flex-end; gap: 10px; margin-top: 14px">
        <button class="btn btn-sm" type="button" :disabled="offset <= 0 || loading" @click="load(Math.max(0, offset - limit))">
          上一页
        </button>
        <button class="btn btn-sm" type="button" :disabled="offset + limit >= total || loading" @click="load(offset + limit)">
          下一页
        </button>
      </div>
    </section>
  </div>
</template>
