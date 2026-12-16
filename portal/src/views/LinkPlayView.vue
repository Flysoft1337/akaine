<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { portalApi, type LinkPlayRoomItem } from '../api'

const status = ref('loading')
const displayHost = ref('')
const rooms = ref<LinkPlayRoomItem[]>([])
const loading = ref(false)
const errorMsg = ref('')
const copied = ref('')
const manualCopy = ref('')
let timer: number | undefined
let pending: AbortController | undefined

async function loadRooms() {
  if (document.hidden || pending) return
  const controller = new AbortController()
  pending = controller
  window.clearTimeout(timer)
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
      if (!document.hidden) timer = window.setTimeout(loadRooms, rooms.value.length ? 3000 : 10000)
      pending = undefined
      loading.value = false
    }
  }
}

function inviteUrl(room: LinkPlayRoomItem) {
  const token = room.share_token
  return token && /^[A-Za-z0-9]{10}$/.test(token) ? 'https://47.100.211.146/' + token : ''
}

function unavailable(room: LinkPlayRoomItem) {
  if (room.player_count >= room.max_players) return '房间已满'
  if (room.is_public) return '请在游戏内匹配'
  if (room.state >= 3) return '本轮结束后可加入'
  return '暂无邀请链接'
}

async function copyText(code: string) {
  manualCopy.value = ''
  try {
    await navigator.clipboard.writeText(code)
    copied.value = code
    setTimeout(() => {
      if (copied.value === code) copied.value = ''
    }, 1500)
  } catch {
    manualCopy.value = code
  }
}

function stateLabel(state: number): string {
  if (state === 2) return '选曲/投票中'
  if (state >= 3) return '游玩中'
  return '等待中'
}

function stopPolling() {
  window.clearTimeout(timer)
  pending?.abort()
  pending = undefined
  loading.value = false
}

function syncPolling() {
  stopPolling()
  if (document.hidden) return
  void loadRooms()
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
          · 每 {{ rooms.length ? 3 : 10 }} 秒自动刷新
        </p>
      </div>
      <button class="btn btn-sm" type="button" :disabled="loading" @click="loadRooms">
        刷新房间
      </button>
    </div>

    <div v-if="manualCopy" class="manual" role="status">
      <label>请长按或选中复制<input readonly :value="manualCopy" @focus="($event.target as HTMLInputElement).select()" /></label>
      <button class="btn btn-sm" @click="manualCopy = ''">关闭</button>
    </div>
    <div v-if="errorMsg" class="alert alert-error" style="margin-top: 12px">{{ errorMsg }}</div>
    <div v-else-if="status === 'loading'" class="skeleton" style="height: 80px; margin-top: 12px" role="status" aria-label="正在获取房间列表"></div>
    <div v-else-if="status !== 'online'" style="padding: 28px; text-align: center; color: var(--text-dim)">
      {{ status === 'disabled' ? '当前服务器未启用 Link Play' : '暂时无法连接 Link Play 节点' }}
    </div>
    <div v-else-if="!rooms.length" style="padding: 28px; text-align: center; color: var(--text-dim)">
      当前暂无活跃联机房间，快去游戏里开一间吧！
    </div>

    <div v-else style="display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 280px), 1fr)); gap: 12px; margin-top: 16px">
      <article
        v-for="rm in rooms"
        :key="rm.room_code"
        style="padding: 14px; border-radius: 12px; background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08)"
      >
        <div style="display: flex; justify-content: space-between; align-items: center">
          <code style="font-size: 1.15rem; font-weight: 800; letter-spacing: 0.08em">{{ rm.room_code }}</code>
          <button class="btn btn-sm" type="button" @click="copyText(rm.room_code)">
            {{ copied === rm.room_code ? '已复制' : '复制房号' }}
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
        <div class="room-actions">
          <template v-if="inviteUrl(rm)">
            <a class="btn btn-primary" :href="inviteUrl(rm)" referrerpolicy="no-referrer">一键进房</a>
            <button class="btn" type="button" @click="copyText(inviteUrl(rm))">
              {{ copied === inviteUrl(rm) ? '已复制' : '复制邀请链接' }}
            </button>
          </template>
          <span v-else>{{ unavailable(rm) }}</span>
        </div>
      </article>
    </div>
    <p v-if="!errorMsg && status === 'online' && rooms.some(inviteUrl)" class="join-hint">
      在 Android 上点击「一键进房」打开 Arclight。未唤起游戏时，可复制房号手动加入。
    </p>
  </section>
</template>

<style scoped>
.room-actions,.manual{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-top:16px}
.room-actions .btn{flex:1;min-height:44px;justify-content:center;font-size:.9rem;padding:10px}
.room-actions span,.join-hint{font-size:.88rem;color:var(--text-dim)}
.manual label{flex:1;min-width:0}
.manual input{display:block;width:100%}
</style>
