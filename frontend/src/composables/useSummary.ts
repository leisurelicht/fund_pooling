import { ref, onMounted, onUnmounted } from 'vue'
import { fetchSummary } from '@/api/portfolio'
import type { Summary } from '@/types/portfolio'

/** 总览数据每 60 秒自动刷新一次。 */
const REFRESH_INTERVAL_MS = 60_000

/**
 * 封装总览数据的请求、轮询与错误状态。
 *
 * 组件挂载时自动拉取一次，之后每 60 秒刷新；卸载时清除定时器。
 *
 * ```vue
 * <script setup lang="ts">
 * const { summary, loading, error } = useSummary()
 * </script>
 * ```
 */
export function useSummary() {
  const summary = ref<Summary | null>(null)
  const loading = ref(true)
  const error = ref<string | null>(null)

  let timer: ReturnType<typeof setInterval> | null = null

  async function refresh(): Promise<void> {
    try {
      error.value = null
      summary.value = await fetchSummary()
    } catch (e) {
      error.value = e instanceof Error ? e.message : '加载总览数据失败'
    } finally {
      loading.value = false
    }
  }

  onMounted(() => {
    refresh()
    timer = setInterval(refresh, REFRESH_INTERVAL_MS)
  })

  onUnmounted(() => {
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
  })

  return { summary, loading, error, refresh }
}