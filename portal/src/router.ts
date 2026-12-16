import { createRouter, createWebHistory } from 'vue-router'
import { authState, ensureAuthLoaded } from './store/auth'
import HomeView from './views/HomeView.vue'
import LeaderboardView from './views/LeaderboardView.vue'
import ChartsView from './views/ChartsView.vue'
import CompareView from './views/CompareView.vue'
import LinkPlayView from './views/LinkPlayView.vue'
import LoginView from './views/LoginView.vue'
import PlayerView from './views/PlayerView.vue'
import SettingsView from './views/SettingsView.vue'

const router = createRouter({
  history: createWebHistory(),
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
  await ensureAuthLoaded()
  if (to.meta.requiresAuth && authState.loaded && !authState.user) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  if (to.name === 'login' && authState.user) {
    return { name: 'me' }
  }
  return true
})

export default router
