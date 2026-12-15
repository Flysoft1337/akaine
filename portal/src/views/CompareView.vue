<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { formatScore, portalApi, type CompareResult } from '../api'
import { authState } from '../store/auth'
import PttBadge from '../components/PttBadge.vue'

const route = useRoute()
const targetA = ref('')
const targetB = ref('')
const loading = ref(false)
const errorMsg = ref('')
const result = ref<CompareResult | null>(null)
let seq = 0

async function runCompare() {
  const a = targetA.value.trim()
  const b = targetB.value.trim()
  if (!a || !b) {
    errorMsg.value = '请输入两位玩家的用户名或好友码'
    return
  }
  const mySeq = ++seq
  loading.value = true
  errorMsg.value = ''
  try {
    const res = await portalApi.comparePlayers(a, b)
    if (mySeq !== seq) return
    result.value = res
  } catch (err: any) {
    if (mySeq !== seq) return
    result.value = null
    errorMsg.value = err?.message || '对比失败'
  } finally {
    if (mySeq === seq) loading.value = false
  }
}

onMounted(() => {
  const qa = typeof route.query.a === 'string' ? route.query.a : ''
  const qb = typeof route.query.b === 'string' ? route.query.b : ''
  targetA.value = qa || authState.user?.user_code || ''
  targetB.value = qb
  if (targetA.value && targetB.value) {
    runCompare()
  }
})
</script>

<template>
  <div style="display: grid; gap: 18px">
    <section class="card">
      <h2 style="margin: 0 0 6px">双人成绩对比</h2>
      <p style="margin: 0 0 14px; color: var(--text-dim); font-size: 0.9rem">
        对比两位玩家的 PTT、B50/B10 与共同谱面分差。
      </p>
      <form style="display: flex; gap: 10px; flex-wrap: wrap; align-items: center" @submit.prevent="runCompare">
        <input v-model="targetA" class="input" style="max-width: 220px" placeholder="玩家 A（用户名 / 好友码）" />
        <span style="color: var(--text-dim); font-weight: 700">VS</span>
        <input v-model="targetB" class="input" style="max-width: 220px" placeholder="玩家 B（用户名 / 好友码）" />
        <button class="btn btn-primary btn-sm" type="submit" :disabled="loading">
          {{ loading ? '对比中...' : '开始对比' }}
        </button>
      </form>
      <LoadingRows v-if="loading" />
      <div v-if="errorMsg" class="alert alert-error" style="margin-top: 12px">{{ errorMsg }}</div>
    </section>

    <template v-if="result">
      <section style="display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 14px">
        <div class="card">
          <div style="display: flex; justify-content: space-between; align-items: center">
            <div>
              <div style="font-size: 0.8rem; color: var(--text-dim)">玩家 A</div>
              <h3 style="margin: 2px 0">{{ result.player_a.name }}</h3>
            </div>
            <PttBadge :raw-ptt="result.player_a.rating_ptt" :display="result.player_a.ptt_display" />
          </div>
          <p style="margin: 8px 0 0; color: var(--text-dim); font-size: 0.86rem">
            B50: {{ result.player_a.b50_avg?.toFixed(4) ?? '--' }} · B10: {{ result.player_a.b10_avg?.toFixed(4) ?? '--' }} · PM {{ result.player_a.stats.pm_count }}
          </p>
        </div>

        <div class="card" style="display: flex; flex-direction: column; justify-content: center; text-align: center">
          <div style="font-size: 0.82rem; color: var(--text-dim)">共同游玩谱面 {{ result.summary.shared_count }} 首</div>
          <div style="font-size: 1.35rem; font-weight: 800; margin-top: 6px">
            <span style="color: var(--success)">{{ result.summary.a_wins }} 胜</span>
            <span style="color: var(--text-dim); margin: 0 8px">/ {{ result.summary.ties }} 平 /</span>
            <span style="color: var(--accent-2)">{{ result.summary.b_wins }} 胜</span>
          </div>
        </div>

        <div class="card">
          <div style="display: flex; justify-content: space-between; align-items: center">
            <div>
              <div style="font-size: 0.8rem; color: var(--text-dim)">玩家 B</div>
              <h3 style="margin: 2px 0">{{ result.player_b.name }}</h3>
            </div>
            <PttBadge :raw-ptt="result.player_b.rating_ptt" :display="result.player_b.ptt_display" />
          </div>
          <p style="margin: 8px 0 0; color: var(--text-dim); font-size: 0.86rem">
            B50: {{ result.player_b.b50_avg?.toFixed(4) ?? '--' }} · B10: {{ result.player_b.b10_avg?.toFixed(4) ?? '--' }} · PM {{ result.player_b.stats.pm_count }}
          </p>
        </div>
      </section>

      <section class="card" style="overflow-x: auto">
        <h3 style="margin: 0 0 12px">共同曲目分差明细</h3>
        <div v-if="!result.shared_scores.length" style="color: var(--text-dim)">两位玩家暂无共同曲目成绩</div>
        <table v-else style="width: 100%; border-collapse: collapse">
          <thead>
            <tr style="text-align: left; border-bottom: 1px solid var(--border); color: var(--text-dim); font-size: 0.82rem">
              <th style="padding: 8px 6px">曲目</th>
              <th style="padding: 8px 6px">{{ result.player_a.name }}</th>
              <th style="padding: 8px 6px">{{ result.player_b.name }}</th>
              <th style="padding: 8px 6px">分差 (A - B)</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in result.shared_scores" :key="`${r.song_id}-${r.difficulty}`" style="border-bottom: 1px solid rgba(255,255,255,0.06)">
              <td style="padding: 8px 6px">
                <strong>{{ r.title }}</strong>
                <span style="margin-left: 6px; font-size: 0.78rem; color: var(--text-dim)">
                  {{ r.difficulty_name }}{{ r.constant ? ' ' + r.constant.toFixed(1) : '' }}
                </span>
              </td>
              <td style="padding: 8px 6px; font-family: monospace" :style="r.winner === 'a' ? 'color: var(--success); font-weight: 700' : ''">
                {{ formatScore(r.a_score) }} ({{ r.a_clear }})
              </td>
              <td style="padding: 8px 6px; font-family: monospace" :style="r.winner === 'b' ? 'color: var(--accent-2); font-weight: 700' : ''">
                {{ formatScore(r.b_score) }} ({{ r.b_clear }})
              </td>
              <td style="padding: 8px 6px; font-family: monospace" :style="r.delta > 0 ? 'color: var(--success)' : r.delta < 0 ? 'color: var(--danger)' : ''">
                {{ r.delta > 0 ? '+' : '' }}{{ r.delta.toLocaleString() }}
              </td>
            </tr>
          </tbody>
        </table>
      </section>
    </template>
  </div>
</template>
