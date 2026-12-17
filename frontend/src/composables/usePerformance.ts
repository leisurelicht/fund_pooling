import { ref, shallowRef, watch, type Ref } from 'vue'
import { fetchPerformance } from '@/api/analytics'
import { ApiError } from '@/api/client'
import { session } from '@/auth/session'
import { snapshotRevision } from '@/composables/useSnapshotRebuild'
import { ledgerRevision } from '@/stores/ledger'
import type { PerformanceRange, PerformanceReport } from '@/types/analytics'

export function usePerformance(range: Ref<PerformanceRange>) {
  const report = shallowRef<PerformanceReport | null>(null)
  const loading = ref(false)
  const error = ref('')
  const attempt = ref(0)
  watch([range, () => session.user, ledgerRevision, snapshotRevision, attempt], async ([period, owner], _, cleanup) => {
    const controller = new AbortController()
    cleanup(() => controller.abort())
    report.value = null
    error.value = ''
    loading.value = !!owner
    if (!owner) return
    try {
      const result = await fetchPerformance(period, owner.id, controller.signal)
      if (!controller.signal.aborted && session.user === owner) report.value = result
    } catch (err) {
      if (!controller.signal.aborted) {
        error.value = err instanceof ApiError ? err.message : '无法读取收益记录，请重试。'
      }
    } finally {
      if (!controller.signal.aborted) loading.value = false
    }
  }, { immediate: true })
  return { report, loading, error, retry: () => { attempt.value++ } }
}
