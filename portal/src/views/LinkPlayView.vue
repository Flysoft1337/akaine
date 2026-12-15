<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { portalApi, type LinkPlayRoomItem } from '../api'

const status = ref('loading')
const displayHost = ref('')
const rooms = ref<LinkPlayRoomItem[]>([])
const loading = ref(false)
const errorMsg = ref('')
const copiedCode = ref('')
let timer: number | undefined
let pending: AbortController | undefined

async function loadRooms() {
  if (document.hidden || pending) return
  const controller = new AbortController()
  pending = controller
  loading.value = true
  try {
    const res = await portalApi.getLinkPlayRooms(controller.signal)
    if (controller.signal.aborted) return
    errorMsg.value = ''
    status.value = res.status
    displayHost.value = res.display_host
    rooms.value = res.rooms
  } catch (err: any) {
    if (controller.signal.aborted) return
    errorMsg.value = err?.message || '获取房间列表失败'
  } finally {
    if (pending === controller) {
      pending = undefined
      loading.value = false
    }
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

function stopPolling() {
  window.clearInterval(timer)
  pending?.abort()
  pending = undefined
  loading.value = false
}

function syncPolling() {
  stopPolling()
  if (document.hidden) return
  void loadRooms()
  timer = window.setInterval(loadRooms, 3000)
}

onMounted(() => {
  document.addEventListener('visibilitychange', syncPolling)
  syncPolling()
})

onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', syncPolling)
  stopPolling()
})
</script>

<template>
  <section class="card">
    <div style="display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap">
      <div>
        <h2 style="margin: 0 0 4px">Link Play 实时房间大厅</h2>
        <p style="margin: 0; color: var(--text-dim); font-size: 0.9rem">
          <template v-if="displayHost">联机节点：<code>{{ displayHost }}</code> · </template>
          <span v-if="errorMsg">状态获取失败</span>
          <span v-else-if="status === 'loading'">正在查询联机节点…</span>
          <strong v-else-if="status === 'online'" style="color: var(--success)">在线</strong>
          <strong v-else style="color: var(--danger)">{{ status === 'disabled' ? '未启用' : '离线' }}</strong>
          · 每 3 秒自动刷新
        </p>
      </div>
      <button class="btn btn-sm" type="button" :disabled="loading" @click="loadRooms">
        刷新房间
      </button>
    </div>

    <div v-if="errorMsg" class="alert alert-error" style="margin-top: 12px">{{ errorMsg }}</div>
    <div v-else-if="status === 'loading'" class="skeleton" style="height: 80px; margin-top: 12px" role="status" aria-label="正在获取房间列表"></div>
    <div v-else-if="status !== 'online'" style="padding: 28px; text-align: center; color: var(--text-dim)">
      {{ status === 'disabled' ? '当前服务器未启用 Link Play' : '暂时无法连接 Link Play 节点' }}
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
