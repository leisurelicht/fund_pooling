import { computed, reactive, ref } from 'vue'
import { fetchPreferences, updatePreferences } from '@/api/preferences'
import { session } from '@/auth/session'
import type { UserPreferences } from '@/types/preferences'

/** 按登录会话创建。切换账号后旧请求只能更新已经卸载的那一份状态。 */
function createPreferences(owner: NonNullable<typeof session.user>) {
  const userId = owner.id
  const value = ref<UserPreferences | null>(null)
  const saving = ref(false)
  const loadFailed = ref(false)
  const cacheKey = `fund-pooling:preferences:${userId}`
  let reading: Promise<void> | null = null
  let refreshAfterSave = false

  function apply(data: UserPreferences) {
    if (session.user !== owner) return
    value.value = data
    loadFailed.value = false
    // 仅缓存外观供该账号下次打开时预览。开关始终以服务端为准。
    try {
      const preview = JSON.stringify({ theme: data.theme, green_up: data.green_up })
      if (window.localStorage.getItem(cacheKey) !== preview) {
        window.localStorage.setItem(cacheKey, preview)
      }
    } catch { /* 禁用本地存储时仍可使用账号偏好 */ }
  }

  function refresh(force = false): Promise<void> {
    if (session.user !== owner) return Promise.resolve()
    if (saving.value) {
      refreshAfterSave = true
      return Promise.resolve()
    }
    // 其他标签页刚确认过修改时，先前发出的读取可能还停留在旧版本。
    if (reading && !force) return reading
    const task = fetchPreferences(userId).then(data => {
      if (reading === task) apply(data)
    }).catch(() => {
      if (reading === task) loadFailed.value = true
    }).finally(() => {
      if (reading === task) reading = null
    })
    reading = task
    return task
  }

  async function save(changes: Partial<UserPreferences>) {
    const before = value.value
    if (session.user !== owner || !before || saving.value || loadFailed.value) return
    // 允许在后台刷新时提交，迟到的读取不能覆盖已保存的修改。
    reading = null
    saving.value = true
    value.value = { ...before, ...changes }
    try {
      apply(await updatePreferences(userId, changes))
    } catch (error) {
      value.value = before
      // 响应中断时写入可能已经成功，只读回核对，避免重复提交。
      refreshAfterSave = true
      throw error
    } finally {
      saving.value = false
      if (refreshAfterSave) {
        refreshAfterSave = false
        await refresh()
      }
    }
  }

  return reactive({ userId, value, saving, loadFailed, cacheKey, refresh, save })
}

export const preferences = computed(() => session.user && createPreferences(session.user))
