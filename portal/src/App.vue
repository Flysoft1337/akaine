<script setup lang="ts">
import { ref, watchEffect, watch } from 'vue'
import { useRouter } from 'vue-router'
import { authState, logoutUser } from './store/auth'
import ProfileSkeleton from './components/ProfileSkeleton.vue'

const router = useRouter()
const more = ref(false)
watch(router.currentRoute, () => more.value = false)
const theme = ref(localStorage.getItem('arclight.mode') || 'auto')
const system = matchMedia('(prefers-color-scheme: light)')
const light = ref(system.matches)
system.addEventListener('change', e => light.value = e.matches)
watchEffect(() => {
  document.documentElement.dataset.mode = theme.value === 'auto' ? (light.value ? 'light' : 'dark') : theme.value
  localStorage.setItem('arclight.mode', theme.value)
})
const openingProfile = window.location.pathname.replace(/\/$/, '') === '/me'
const navQuery = ref('')

function submitNavSearch() {
  const q = navQuery.value.trim()
  if (!q) return
  navQuery.value = ''
  router.push({ name: 'player', params: { target: q } })
}

async function onLogout() {
  try {
    await logoutUser()
  } catch {
    // Redirect even if server logout fails
  } finally {
    router.push('/')
  }
}
</script>

<template>
  <div>
    <header class="navbar">
      <div class="navbar-inner">
        <router-link class="brand" to="/">
          <img class="brand-mark" src="/assets/arclight-70.png" alt="" width="28" height="28" />
          <span>Arclight Portal</span>
        </router-link>

        <form class="nav-search" @submit.prevent="submitNavSearch">
          <input v-model="navQuery" type="text" placeholder="查玩家（用户名 / 好友码）" />
          <button class="btn btn-sm" type="submit">查分</button>
        </form>

        <select class="mode" aria-label="配色模式" v-model="theme">
          <option value="auto">跟随系统</option><option value="dark">深色</option><option value="light">浅色</option>
        </select>
        <nav class="nav-links" :class="{expanded:more}" @keydown.esc="more=false">
          <router-link class="nav-link" to="/">广场</router-link>
          <router-link class="nav-link" to="/leaderboard">排行榜</router-link>
          <router-link class="nav-link" to="/charts">曲库</router-link>
          <router-link class="nav-link" to="/compare">对比</router-link>
          <router-link class="nav-link" to="/linkplay">联机</router-link>
          <template v-if="authState.user">
            <router-link class="nav-link" to="/studio">分析</router-link>
            <router-link class="nav-link" to="/me">我的</router-link>
            <a v-if="authState.user.portal_role" class="nav-link" href="/portal/api/admin/web/">管理中心</a>
            <router-link class="nav-link" to="/messages">消息</router-link>
            <router-link class="nav-link" to="/settings">设置</router-link>
            <button class="btn btn-sm" type="button" @click="onLogout">退出 ({{ authState.user.name }})</button>
          </template>
          <template v-else-if="authState.loaded">
            <router-link class="btn btn-sm btn-primary" to="/login">登录</router-link>
          </template>
        </nav>
      </div>
    </header>

    <nav class="dock" aria-label="快捷导航">
      <router-link to="/">广场</router-link><router-link to="/charts">曲库</router-link>
      <router-link to="/studio">分析</router-link>
      <router-link :to="authState.user?'/me':'/login'">{{ authState.user?'我的':'登录' }}</router-link>
      <button :aria-expanded="more" @click="more=!more">{{ more?'收起':'更多' }}</button>
    </nav>
    <main class="container" @click="more=false">
      <ProfileSkeleton v-if="openingProfile && !authState.loaded" />
      <div v-else :key="$route.path" class="route-enter"><router-view /></div>
    </main>
  </div>
</template>
