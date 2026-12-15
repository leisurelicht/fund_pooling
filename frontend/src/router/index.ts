import { createRouter, type RouterHistory, type RouterOptions } from 'vue-router'

import { loadSession, session } from '@/auth/session'
import { restorePageScroll } from '@/composables/usePageScroll'
import { installListHistory } from './listHistory'

const CHUNK_RELOAD_KEY = 'chunk-reload'

const options: Omit<RouterOptions, 'history'> = {
  scrollBehavior(to, from, saved) {
    if (to.name === 'asset-detail') return saved ?? { top: 0 }
    // 两个列表在异步表格渲染完成后自行恢复，避免浏览器先按骨架屏高度截断滚动。
    if (to.name === 'home' || to.name === 'transactions') {
      if (to.name !== from.name && !saved) return { top: 0 }
      return false
    }
    // 从长列表切换一级入口时显示新页面的开头，保留同页查询和历史导航的位置。
    if (to.name === 'sips' || to.name === 'settings') {
      if (saved) return restorePageScroll(to, saved)
      return to.name === from.name ? false : { top: 0 }
    }
    if (to.name === 'analysis' && to.name !== from.name) return saved ?? { top: 0 }
    return saved ?? false
  },
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
      meta: { public: true },
    },
    {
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
}

export function createAppRouter(history: RouterHistory) {
  const router = createRouter({ ...options, history })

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

  installListHistory(router)

  // 重新部署后，旧页面的 lazy chunk 文件名已变，加载 404 时自动刷新一次
  router.onError((error: unknown) => {
    const message = error instanceof Error ? error.message : String(error)
    if (!/dynamically imported module|Importing a module script failed/i.test(message)) return
    try {
      if (sessionStorage.getItem(CHUNK_RELOAD_KEY)) return
      sessionStorage.setItem(CHUNK_RELOAD_KEY, '1')
    } catch { return } // 无法记录重试时不自动刷新，以免循环。
    window.location.reload()
  })

  router.afterEach(() => {
    try { sessionStorage.removeItem(CHUNK_RELOAD_KEY) } catch { /* 浏览器已禁用存储 */ }
  })

  return router
}
