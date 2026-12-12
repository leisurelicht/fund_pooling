import { createRouter, createWebHistory } from 'vue-router'

import { loadSession, session } from '@/auth/session'

const CHUNK_RELOAD_KEY = 'chunk-reload'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
      meta: { public: true },
    },
    {
      // 总览页（03-overview 实现后填充内容）
      path: '/',
      name: 'home',
      component: () => import('@/views/HomeView.vue'),
    },
    {
      path: '/transactions',
      name: 'transactions',
      component: () => import('@/views/TransactionsView.vue'),
    },
    {
      path: '/transactions/:id(\\d+)',
      name: 'transaction-detail',
      component: () => import('@/views/TransactionDetailView.vue'),
    },
    {
      path: '/sips',
      name: 'sips',
      component: () => import('@/views/SipsView.vue'),
    },
    {
      path: '/analysis',
      name: 'analysis',
      component: () => import('@/views/AnalysisView.vue'),
    },
    {
      path: '/settings',
      name: 'settings',
      component: () => import('@/views/SettingsView.vue'),
    },
    {
      path: '/assets/:code?',
      name: 'asset-detail',
      component: () => import('@/views/AssetDetailView.vue'),
    },
    {
      // 运维页：需登录，但不套站点顶栏
      path: '/status',
      name: 'status',
      component: () => import('@/views/StatusView.vue'),
      meta: { bare: true },
    },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

/**
 * 全局守卫：
 * - 未登录访问受保护页面 → 跳 /login?redirect=<原地址>
 * - 已登录访问 /login       → 跳首页
 */
router.beforeEach(async (to) => {
  await loadSession()

  if (to.meta.public) {
    if (session.user && to.name === 'login') {
      return { name: 'home' }
    }
    return true
  }

  if (!session.user) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  return true
})

// 重新部署后，旧页面的 lazy chunk 文件名已变，加载 404 时自动刷新一次
router.onError((error: unknown) => {
  const message = error instanceof Error ? error.message : String(error)
  if (!/dynamically imported module|Importing a module script failed/i.test(message)) return
  if (sessionStorage.getItem(CHUNK_RELOAD_KEY)) return
  sessionStorage.setItem(CHUNK_RELOAD_KEY, '1')
  window.location.reload()
})

router.afterEach(() => {
  sessionStorage.removeItem(CHUNK_RELOAD_KEY)
})

export default router