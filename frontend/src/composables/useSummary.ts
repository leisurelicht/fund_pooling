import { ref, onMounted, onBeforeUnmount } from 'vue'
import { fetchSummary } from '@/api/portfolio'
import type { Summary } from '@/types/portfolio'

/** 初次加载总览，后续由总览页统一刷新指标和持仓表。 */
export function useSummary() {
  const summary = ref<Summary | null>(null)
  const loading = ref(true)
  const error = ref<string | null>(null)
  let version = 0

  async function refresh(periodic = false): Promise<void> {
    if (periodic && loading.value) return
    const request = ++version
    try {
      error.value = null
      loading.value = true
      const result = await fetchSummary()
      if (request === version) summary.value = result
    } catch (e) {
      if (request === version) error.value = e instanceof Error ? e.message : '加载总览数据失败'
    } finally {
      if (request === version) loading.value = false
    }
  }

  onMounted(() => refresh())
  onBeforeUnmount(() => { version++ })
  return { summary, loading, error, refresh }
}
