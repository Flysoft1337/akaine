<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { portalApi, type LinkPlayRoomItem } from '../api'

const status = ref('loading')
const displayHost = ref('')
const rooms = ref<LinkPlayRoomItem[]>([])
const loading = ref(false)
const errorMsg = ref('')
const copiedCode = ref('')
let seq = 0

async function loadRooms() {
  const mySeq = ++seq
  loading.value = true
  errorMsg.value = ''
  try {
    const res = await portalApi.getLinkPlayRooms()
    if (mySeq !== seq) return
    status.value = res.status
    displayHost.value = res.display_host
    rooms.value = res.rooms
  } catch (err: any) {
    if (mySeq !== seq) return
    errorMsg.value = err?.message || '获取房间列表失败'
  } finally {
    if (mySeq === seq) loading.value = false
  }
}

async function copyCode(code: string) {
  try {
    await navigator.clipboard.writeText(code)
    copiedCode.value = code
    setTimeout(() => {
      if (copiedCode.value === code) copiedCode.value = ''
    }, 1500)
  } catch {
    // ignore clipboard block
  }
}

function stateLabel(state: number): string {
  if (state === 2) return '选曲/投票中'
  if (state >= 3) return '游玩中'
  return '等待中'
}

onMounted(loadRooms)
</script>

<template>
  <section class="card">
    <div style="display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap">
      <div>
        <h2 style="margin: 0 0 4px">Link Play 实时房间大厅</h2>
        <p style="margin: 0; color: var(--text-dim); font-size: 0.9rem">
          联机节点：<code>{{ displayHost || '未配置' }}</code> · 状态：
          <strong :style="status === 'online' ? 'color: #7ee787' : 'color: #ff9c7a'">{{ status }}</strong>
        </p>
      </div>
      <button class="btn btn-sm" type="button" :disabled="loading" @click="loadRooms">
        {{ loading ? '刷新中...' : '刷新房间' }}
      </button>
    </div>

    <div v-if="errorMsg" class="alert alert-error" style="margin-top: 12px">{{ errorMsg }}</div>
    <div v-else-if="status !== 'online'" style="padding: 28px; text-align: center; color: var(--text-dim)">
      当前 Link Play 服务未上线或未启用
    </div>
    <div v-else-if="!rooms.length" style="padding: 28px; text-align: center; color: var(--text-dim)">
      当前暂无活跃联机房间，快去游戏里开一间吧！
    </div>

    <div v-else style="display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 12px; margin-top: 16px">
      <article
        v-for="rm in rooms"
        :key="rm.room_code"
        style="padding: 14px; border-radius: 12px; background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)"
      >
        <div style="display: flex; justify-content: space-between; align-items: center">
          <code style="font-size: 1.15rem; font-weight: 800; letter-spacing: 0.08em">{{ rm.room_code }}</code>
          <button class="btn btn-sm" type="button" @click="copyCode(rm.room_code)">
            {{ copiedCode === rm.room_code ? '已复制' : '复制房号' }}
          </button>
        </div>
        <div style="margin: 8px 0; font-size: 0.85rem; color: var(--text-dim)">
          {{ stateLabel(rm.state) }} · {{ rm.player_count }} / {{ rm.max_players }} 人
        </div>
        <div style="display: flex; gap: 6px; flex-wrap: wrap">
          <span
            v-for="pl in rm.players"
            :key="pl.name"
            style="padding: 3px 8px; border-radius: 999px; font-size: 0.8rem; background: rgba(255,255,255,0.08)"
          >
            {{ pl.name }}<template v-if="pl.is_host"> (房主)</template>
          </span>
        </div>
      </article>
    </div>
  </section>
</template>
