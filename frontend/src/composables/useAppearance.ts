import { onScopeDispose, readonly, ref, watchSyncEffect } from 'vue'

interface Appearance {
  theme: 'system' | 'light' | 'dark'
  greenUp: boolean
}

const storageKey = 'preferes-ui'
const defaults: Appearance = { theme: 'system', greenUp: false }
const appearance = ref(defaults)
const saveFailed = ref(false)

function load() {
  try {
    const value = JSON.parse(window.localStorage.getItem(storageKey) ?? 'null')
    appearance.value = {
      theme: value?.theme === 'dark' || value?.theme === 'light' ? value.theme : 'system',
      greenUp: value?.greenUp === true,
    }
  } catch {
    appearance.value = defaults
  }
  saveFailed.value = false
}

/** 根组件只安装一次。离开设置页后，其他页面仍能跟随系统和其他标签页。 */
export function setupAppearance() {
  const media = window.matchMedia('(prefers-color-scheme: dark)')
  const root = document.documentElement.dataset
  load()
  watchSyncEffect(onCleanup => {
    const { theme, greenUp } = appearance.value
    root.greenUp = String(greenUp)
    if (theme !== 'system') {
      root.theme = theme
      return
    }
    const followSystem = () => { root.theme = media.matches ? 'dark' : 'light' }
    followSystem()
    media.addEventListener('change', followSystem)
    onCleanup(() => media.removeEventListener('change', followSystem))
  })

  function sync(event: StorageEvent) {
    if ((event.key === storageKey || event.key === null) && event.storageArea === window.localStorage) load()
  }
  window.addEventListener('storage', sync)
  onScopeDispose(() => window.removeEventListener('storage', sync))
}

function update(change: Partial<Appearance>) {
  appearance.value = { ...appearance.value, ...change }
  try {
    window.localStorage.setItem(storageKey, JSON.stringify(appearance.value))
    saveFailed.value = false
  } catch {
    // 浏览器禁用本地存储时保留本页的选择。
    saveFailed.value = true
  }
}

export function useAppearance() {
  return { appearance: readonly(appearance), saveFailed: readonly(saveFailed), update }
}
