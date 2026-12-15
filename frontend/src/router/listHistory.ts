import type { Router } from 'vue-router'
import { session } from '@/auth/session'

/** 历史 URL 也可能带有上一位登录用户的资产代码等筛选条件。 */
export function installListHistory(router: Router) {
  const { history } = router.options
  router.beforeEach((to, from) => {
    const owner = history.state.listOwner
    // 会话过期时登录页替换原条目，登录后的 replace 仍需检查该条目的原账户。
    if ((to.name === 'home' || to.name === 'transactions') && (history.location === to.fullPath || from.name === 'login')
        && owner != null && owner !== session.user?.id && Object.keys(to.query).length) {
      return { name: to.name, replace: true }
    }
  })
  router.afterEach((to, _from, failure) => {
    if (failure || !session.user || (to.name !== 'home' && to.name !== 'transactions')) return
    // 相同 URL 和 position 可能属于被新 push 覆盖的前进分支，末尾条目的 forward 也总是 null。
    // 标识随历史条目保留，前进、后退与刷新都能重新取到。
    if (history.state.listOwner !== session.user.id || !history.state.listEntry) {
      const listEntry = crypto.getRandomValues(new Uint32Array(4)).join('-')
      history.replace(to.fullPath, { ...history.state, listOwner: session.user.id, listEntry })
    }
  })
}
