import { onBeforeUnmount, ref, watch } from 'vue'
import { ApiError } from '@/api/client'
import { fetchSipPlans, type SipPlanQuery } from '@/api/portfolio'
import type { SIPPlansResponse } from '@/types/portfolio'

type Filters = Pick<SipPlanQuery, 'asset_code' | 'channel_id'>

/** 筛选变更从第一页重新加载，避免旧资产或渠道的异步结果覆盖当前选择。 */
export function useSIPPlans(filters: () => Filters | null = () => ({})) {
  const result = ref<SIPPlansResponse | null>(null)
  const page = ref(1)
  const loading = ref(false)
  const error = ref('')
  let version = 0
  let requestedPage = 1
  let requestedPlan: number | undefined

  async function load(target: number, locate?: number): Promise<void> {
    const query = filters()
    const request = ++version
    if (!query) {
      loading.value = false
      return
    }
    requestedPage = target
    requestedPlan = locate
    error.value = ''
    loading.value = true
    try {
      const response = await fetchSipPlans({ ...query, ...(locate ? { locate } : { page: target }) })
      if (request !== version) return
      result.value = response
      page.value = response.page ?? target
    } catch (e) {
      if (request !== version) return
      if (e instanceof ApiError && e.status === 404 && target > 1) {
        await load(1)
        return
      }
      error.value = '定投计划加载失败，请重试。'
    } finally {
      if (request === version) loading.value = false
    }
  }

  function stayOnPage() {
    // A newly opened/closed dialog keeps the visible page. Discard any older
    // pending navigation, but let the initial load finish if nothing is visible yet.
    if (!result.value) return
    version++
    requestedPage = page.value
    requestedPlan = undefined
    loading.value = false
  }

  watch(filters, () => {
    result.value = null
    page.value = 1
    error.value = ''
    void load(1)
  }, { immediate: true })
  onBeforeUnmount(() => { version++ })

  return { result, page, loading, error, load, stayOnPage, retry: () => load(requestedPage, requestedPlan) }
}
