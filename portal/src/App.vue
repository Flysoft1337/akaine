<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { authState, logoutUser } from './store/auth'
import ProfileSkeleton from './components/ProfileSkeleton.vue'

const router = useRouter()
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

        <nav class="nav-links">
          <router-link class="nav-link" to="/">广场</router-link>
          <router-link class="nav-link" to="/leaderboard">排行榜</router-link>
          <router-link class="nav-link" to="/charts">曲库</router-link>
          <router-link class="nav-link" to="/compare">对比</router-link>
          <router-link class="nav-link" to="/linkplay">联机</router-link>
          <template v-if="authState.user">
            <router-link class="nav-link" to="/me">我的</router-link>
            <a v-if="authState.user.portal_role" class="nav-link" href="/portal/api/admin/web/">管理中心</a>
            <router-link class="nav-link" to="/settings">设置</router-link>
            <button class="btn btn-sm" type="button" @click="onLogout">退出 ({{ authState.user.name }})</button>
          </template>
          <template v-else-if="authState.loaded">
            <router-link class="btn btn-sm btn-primary" to="/login">登录</router-link>
          </template>
        </nav>
      </div>
    </header>

    <main class="container">
            <router-link class="nav-link" to="/studio">分析</router-link>
      <ProfileSkeleton v-if="openingProfile && !authState.loaded" />
      <router-view v-else />
    </main>
  </div>
</template>
