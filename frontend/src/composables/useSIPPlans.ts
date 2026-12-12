import { onBeforeUnmount, ref, watch } from 'vue'
import { ApiError } from '@/api/client'
import { fetchSipPlans, type SipPlanQuery } from '@/api/portfolio'
import type { Paginated, SIPPlan } from '@/types/portfolio'

type Filters = Pick<SipPlanQuery, 'asset_code' | 'channel_id'>

/** 筛选变更从第一页重新加载，避免旧资产或渠道的异步结果覆盖当前选择。 */
export function useSIPPlans(filters: () => Filters | null = () => ({})) {
  const result = ref<Paginated<SIPPlan> | null>(null)
  const page = ref(1)
  const loading = ref(false)
  const error = ref('')
  let version = 0
  let requestedPage = 1

  async function load(target: number): Promise<void> {
    const query = filters()
    const request = ++version
    if (!query) {
      loading.value = false
      return
    }
    requestedPage = target
    error.value = ''
    loading.value = true
    try {
      const response = await fetchSipPlans({ ...query, page: target })
      if (request !== version) return
      result.value = response
      page.value = target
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

  watch(filters, () => {
    result.value = null
    page.value = 1
    error.value = ''
    void load(1)
  }, { immediate: true })
  onBeforeUnmount(() => { version++ })

  return { result, page, loading, error, load, retry: () => load(requestedPage) }
}
