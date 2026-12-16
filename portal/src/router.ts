import { createRouter, createWebHistory } from 'vue-router'
import { authState, ensureAuthLoaded } from './store/auth'
import HomeView from './views/HomeView.vue'
const LeaderboardView = () => import('./views/LeaderboardView.vue')
const ChartsView = () => import('./views/ChartsView.vue')
const CompareView = () => import('./views/CompareView.vue')
const LinkPlayView = () => import('./views/LinkPlayView.vue')
const LoginView = () => import('./views/LoginView.vue')
const PlayerView = () => import('./views/PlayerView.vue')
const SettingsView = () => import('./views/SettingsView.vue')

const router = createRouter({
  history: createWebHistory(),
  scrollBehavior(_to, _from, saved) {
    if (!saved) return { top: 0 }
    const position = saved
    return new Promise<typeof position>(resolve => {
      const start = performance.now()
      function restore() {
        if (document.documentElement.scrollHeight >= position.top + innerHeight || performance.now() - start > 1200) resolve(position)
        else requestAnimationFrame(restore)
      }
      requestAnimationFrame(restore)
    })
  },
  routes: [
    { path: '/messages', component: () => import('./views/MessagesView.vue'), meta: { requiresAuth: true } },
    { path: '/status', component: () => import('./views/StatusView.vue') },
    { path: '/download', component: () => import('./views/DownloadView.vue') },
    { path: '/studio', component: () => import('./views/StudioView.vue'), meta: { requiresAuth: true } },
    { path: '/join', component: () => import('./views/JoinView.vue') },
    { path: '/', name: 'home', component: HomeView },
    { path: '/leaderboard', name: 'leaderboard', component: LeaderboardView },
    { path: '/charts', name: 'charts', component: ChartsView },
    { path: '/compare', name: 'compare', component: CompareView },
    { path: '/linkplay', name: 'linkplay', component: LinkPlayView },
    { path: '/login', name: 'login', component: LoginView },
    { path: '/me', name: 'me', component: PlayerView, meta: { requiresAuth: true, isMe: true } },
    { path: '/u/:target', name: 'player', component: PlayerView },
    { path: '/settings', name: 'settings', component: SettingsView, meta: { requiresAuth: true } },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

router.beforeEach(async (to) => {
  if (to.meta.requiresAuth || to.name === 'login') await ensureAuthLoaded()
  else void ensureAuthLoaded()
  if (to.meta.requiresAuth && authState.loaded && !authState.user) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  if (to.name === 'login' && authState.user) {
    return { name: 'me' }
  }
  return true
})

export default router
