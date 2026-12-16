<script setup lang="ts">
import PlayerSearch from './components/PlayerSearch.vue'
import { remember } from './recent'
import { ref, computed, watchEffect, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { authState, logoutUser } from './store/auth'
import ProfileSkeleton from './components/ProfileSkeleton.vue'

const router = useRouter()
const route = useRoute()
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
const THEME_ORDER = ['auto', 'dark', 'light'] as const
const THEME_LABEL: Record<string, string> = { auto: '跟随系统', dark: '深色', light: '浅色' }
const themeLabel = computed(() => THEME_LABEL[theme.value] || '跟随系统')
function cycleTheme() {
  const i = THEME_ORDER.indexOf(theme.value as typeof THEME_ORDER[number])
  theme.value = THEME_ORDER[(i + 1) % THEME_ORDER.length]
}

type NavItem = { to?: string; href?: string; name: string }
const groups = computed<{ label: string; items: NavItem[] }[]>(() => {
  const g: { label: string; items: NavItem[] }[] = [
    { label: '社区', items: [{ to: '/', name: '广场' }, { to: '/leaderboard', name: '排行榜' }, { to: '/charts', name: '曲库' }] },
    { label: '工具', items: [{ to: '/compare', name: '对比' }, { to: '/linkplay', name: '联机' }] },
  ]
  const u = authState.user
  if (u) {
    const items: NavItem[] = [{ to: '/studio', name: '分析' }, { to: '/me', name: '我的' }, { to: '/messages', name: '消息' }, { to: '/settings', name: '设置' }]
    if (u.portal_role) items.push({ href: '/portal/api/admin/web/', name: '管理中心' })
    g.push({ label: '我的', items })
  }
  return g
})
function isActive(to: string) {
  return to === '/' ? route.path === '/' : route.path === to || route.path.startsWith(to + '/')
}
function groupActive(items: NavItem[]) {
  return items.some(it => it.to && isActive(it.to))
}
const openingProfile = window.location.pathname.replace(/\/$/, '') === '/me'
const navQuery = ref('')

function submitNavSearch() {
  const q = navQuery.value.trim()
  if (!q) return
  remember("searched", q)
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

const refreshId = ref(0)
const pull = ref(0)
let startY: number | null = null
function beginPull(e: TouchEvent) {
  startY = null
  if (scrollY > 0 || e.touches.length !== 1 || !['home','player','me','linkplay','charts','leaderboard'].includes(String(route.name))) return
  if ((e.target as Element).closest('input,button,a,select,dialog,textarea,[role=dialog]')) return
  startY = e.touches[0].clientY
}
function movePull(e: TouchEvent) {
  if (startY === null) return
  if (e.touches.length !== 1 || scrollY > 0) return finishPull(false)
  pull.value = Math.max(0, e.touches[0].clientY - startY)
}
function finishPull(refresh: boolean) {
  if (refresh && pull.value >= 90) refreshId.value++
  pull.value = 0
  startY = null
}
watch(() => route.path, () => finishPull(false))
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
          <PlayerSearch list-id="nav-players" v-model="navQuery" type="text" placeholder="查玩家（用户名 / 好友码）" />
          <button class="btn btn-sm" type="submit">查分</button>
        </form>

        <button class="mode-btn" type="button" @click="cycleTheme"
          :title="'配色模式：' + themeLabel + '（点击切换）'" :aria-label="'配色模式：' + themeLabel + '，点击切换'">
          <svg v-if="theme === 'light'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>
          <svg v-else-if="theme === 'dark'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>
          <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/></svg>
        </button>
        <nav class="nav-links" :class="{expanded:more}" @keydown.esc="more=false">
          <div v-for="g in groups" :key="g.label" class="nav-group" :class="{active:groupActive(g.items)}">
            <button class="nav-group-btn" type="button" :aria-label="'展开 ' + g.label">
              {{ g.label }}
              <svg class="caret" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>
            </button>
            <div class="nav-menu">
              <template v-for="it in g.items" :key="it.name">
                <router-link v-if="it.to" :to="it.to" @click="more=false">{{ it.name }}</router-link>
                <a v-else :href="it.href" @click="more=false">{{ it.name }}</a>
              </template>
            </div>
          </div>
          <template v-if="authState.user">
            <button class="btn btn-sm nav-logout" type="button" @click="onLogout">退出 ({{ authState.user.name }})</button>
          </template>
          <template v-else-if="authState.loaded">
            <router-link class="btn btn-sm btn-primary" to="/login" @click="more=false">登录</router-link>
          </template>
        </nav>
      </div>
    </header>

    <nav class="dock" aria-label="快捷导航">
      <router-link to="/">广场</router-link><router-link to="/linkplay">联机</router-link>
      <router-link to="/studio">分析</router-link>
      <router-link :to="authState.user?'/me':'/login'">{{ authState.user?'我的':'登录' }}</router-link>
      <button :aria-expanded="more" @click="more=!more">{{ more?'收起':'更多' }}</button>
    </nav>
    <main class="container" :class="{ pullable: ['home','player','me','linkplay','charts','leaderboard'].includes(String(route.name)) }" @click="more=false" @touchstart.passive="beginPull" @touchmove.passive="movePull"
      @touchend="finishPull(true)" @touchcancel="finishPull(false)">
      <div v-if="pull > 16" class="pull" role="status">{{ pull >= 90 ? '松开刷新' : '下拉刷新' }}</div>
      <section v-if="route.meta.requiresAuth && !authState.loaded && !authState.loading" class="card" role="alert">
        <h2>暂时无法确认登录状态</h2>
        <p>连接恢复后可重新检查，无需再次输入密码。</p>
        <a class="btn btn-primary" :href="route.fullPath">重新检查</a>
      </section>
      <ProfileSkeleton v-else-if="(route.meta.requiresAuth || openingProfile) && !authState.loaded" />
      <div v-else :key="$route.path + refreshId" class="route-enter"><router-view /></div>
    </main>
  </div>
</template>

<style>
@media (pointer: coarse) {
  html:has(main.pullable) { overscroll-behavior-y: contain }
}
.pull { text-align:center; color:var(--text-dim); padding:10px }
</style>
