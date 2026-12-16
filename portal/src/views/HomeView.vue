<script setup lang="ts">
import PlayerSearch from '../components/PlayerSearch.vue'
import { recent, remember, clearRecent } from '../recent'
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { requestJson, charIconUrl, portalApi, type PublicPlayerListItem } from '../api'
import PttBadge from '../components/PttBadge.vue'
import { authState } from '../store/auth'

const news = ref('')
onMounted(() => requestJson<{body:string}>('/portal/api/news').then(r => news.value = r.body).catch(() => {}))
const router = useRouter()
const query = ref('')
const players = ref<PublicPlayerListItem[]>([])
const loading = ref(false)
const error = ref('')
let searchSeq = 0

async function loadPlayers(q = '') {
  const seq = ++searchSeq
  loading.value = true
  error.value = ''
  try {
    const res = await portalApi.searchPlayers(q, 24)
    if (seq === searchSeq) {
      players.value = res.items
    }
  } catch (err: any) {
    if (seq === searchSeq) {
      error.value = err?.message || '加载公开玩家列表失败'
    }
  } finally {
    if (seq === searchSeq) {
      loading.value = false
    }
  }
}

function goLookup() {
  const target = query.value.trim()
  if (!target) {
    loadPlayers('')
    return
  }
  remember('searched', target)
  router.push({ name: 'player', params: { target } })
}

function onImgError(e: Event) {
  ;(e.target as HTMLImageElement).style.visibility = 'hidden'
}

onMounted(() => {
  loadPlayers()
})
</script>

<template>
  <div style="display:flex;justify-content:flex-end;gap:14px;margin-bottom:12px">
    <router-link class="btn btn-sm" to="/status">服务状态</router-link>
    <router-link class="btn btn-sm btn-primary" to="/download">下载 Arclight</router-link>
  </div>
  <aside class="card" v-if="news" style="white-space:pre-wrap;overflow-wrap:anywhere;margin-bottom:18px"><strong>公告</strong><p>{{ news }}</p></aside>
  <div>
    <section class="card hero">
      <h1>Arclight 玩家门户</h1>
      <p>查询公开玩家档案、Best 50 与历史成绩单，生成 B50 / 单曲成绩图，或登录管理账号安全。</p>
      <form class="hero-search" @submit.prevent="goLookup">
        <PlayerSearch
          v-model="query" list-id="players"
          class="input"
          type="text"
          placeholder="输入用户名或 9 位好友码直达主页..."
        />
        <button class="btn btn-primary" type="submit">查询主页</button>
      </form>
      <div v-if="recent.visited.length || recent.searched.length" class="recents">
        <div v-for="(list, key) in recent" :key="key">
          <template v-if="list.length">
            <span>{{ key === 'searched' ? '搜索历史' : '最近访问' }}</span>
            <router-link v-for="name in list" :key="name" :to="{name:'player',params:{target:name}}">{{ name }}</router-link>
          </template>
        </div>
        <button class="btn btn-sm" @click="clearRecent">清除记录</button>
      </div>
      <div style="display: flex; justify-content: center; gap: 10px; flex-wrap: wrap">
        <router-link v-if="authState.user" class="btn" to="/me">
          进入我的主页（{{ authState.user.name }}）
        </router-link>
        <router-link v-else class="btn" to="/login">玩家登录 / 改密</router-link>
        <button class="btn" type="button" @click="loadPlayers(query.trim())">筛选列表</button>
      </div>
    </section>

    <section>
      <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px">
        <h2 style="margin: 0; font-size: 1.12rem">公开玩家广场</h2>
        <span style="font-size: 0.85rem; color: var(--text-muted)">仅展示开启公开主页的玩家</span>
      </div>

      <div v-if="error" class="alert alert-error">{{ error }}</div>
      <LoadingRows v-else-if="loading" />
      <div v-else-if="!players.length" class="card" style="color: var(--text-dim)">
        暂无匹配的公开玩家。
      </div>
      <div v-else class="player-grid">
        <router-link
          v-for="p in players"
          :key="p.user_id"
          class="player-tile"
          :to="{ name: 'player', params: { target: p.user_code || p.name } }"
        >
          <img
            class="avatar"
            :src="charIconUrl(p.character_id, p.is_char_uncapped)"
            :alt="p.name"
            @error="onImgError"
          />
          <div style="min-width: 0; flex: 1">
            <div style="font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis">
              {{ p.name }}
            </div>
            <div class="num" style="font-size: 0.8rem; color: var(--text-muted); margin-bottom: 5px">
              ID {{ p.user_code }}
            </div>
            <PttBadge :raw-ptt="p.rating_ptt" :display="p.ptt_display" />
          </div>
        </router-link>
      </div>
    </section>
  </div>
</template>

<style scoped>
.recents { margin: 0 auto 18px; font-size: .86rem; color: var(--text-dim) }
.recents div { display:flex; flex-wrap:wrap; justify-content:center; gap:12px; margin:8px; overflow-wrap:anywhere }
</style>
