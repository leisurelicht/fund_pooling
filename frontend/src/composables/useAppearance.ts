import { computed, onScopeDispose, ref, watch, watchSyncEffect } from 'vue'
import { ApiError } from '@/api/client'
import { session } from '@/auth/session'
import { preferences } from '@/stores/preferences'
import type { UserPreferences } from '@/types/preferences'

type Appearance = Pick<UserPreferences, 'theme' | 'green_up'>
const defaults: Appearance = { theme: 'system', green_up: false }

function preview(key: string): Appearance {
  try {
    const cached = JSON.parse(window.localStorage.getItem(key) ?? 'null')
    return {
      theme: cached?.theme === 'dark' || cached?.theme === 'light' ? cached.theme : 'system',
      green_up: cached?.green_up === true,
    }
  } catch {
    return defaults
  }
}

const appearance = computed<Appearance>(() => {
  const account = preferences.value
  if (!account) return defaults
  return account.value ?? preview(account.cacheKey)
})

/** 根组件只安装一次，登录和切换账号时立即替换外观，系统主题在本机解析。 */
export function setupAppearance() {
  const media = window.matchMedia('(prefers-color-scheme: dark)')
  const root = document.documentElement.dataset
  watch(preferences, account => { void account?.refresh() }, { immediate: true, flush: 'sync' })
  watchSyncEffect(onCleanup => {
    // 等待登录守卫期间沿用入口页已经确认过的主题，避免刷新时闪白。
    if (root.sessionUser && !session.loaded && !session.user) return
    const { theme, green_up } = appearance.value
    root.greenUp = String(green_up)
    if (theme !== 'system') {
      root.theme = theme
      return
    }
    const followSystem = () => { root.theme = media.matches ? 'dark' : 'light' }
    followSystem()
    media.addEventListener('change', followSystem)
    onCleanup(() => media.removeEventListener('change', followSystem))
  })

  function refresh() {
    void preferences.value?.refresh()
  }
  function sync(event: StorageEvent) {
    const account = preferences.value
    if (account && (event.key === account.cacheKey || event.key === null)) void account.refresh(true)
  }
  window.addEventListener('storage', sync)
  window.addEventListener('focus', refresh)
  onScopeDispose(() => {
    window.removeEventListener('storage', sync)
    window.removeEventListener('focus', refresh)
  })
}

export function useAppearance() {
  const error = ref('')
  const ready = computed(() => {
    const current = preferences.value
    return !!current?.value && !current.saving && !current.loadFailed
  })

  async function update(change: Partial<Appearance>) {
    if (!ready.value) return
    error.value = ''
    try {
      await preferences.value?.save(change)
    } catch (reason) {
      error.value = reason instanceof ApiError && reason.status < 500
        ? reason.message : '未收到外观保存结果，请核对当前选择。'
    }
  }

  return { appearance, ready, error, update }
}
