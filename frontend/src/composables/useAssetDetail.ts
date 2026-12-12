import { computed, ref, toValue, watch, type MaybeRefOrGetter } from 'vue'
import { ApiError } from '@/api/client'
import { fetchAssetDetail } from '@/api/portfolio'
import { session } from '@/auth/session'
import { ledgerRevision } from '@/composables/useRecordEntry'
import type { AssetDetail } from '@/types/portfolio'

export function useAssetDetail(code: MaybeRefOrGetter<string>) {
  const asset = ref<AssetDetail | null>(null)
  const loading = ref(false)
  const error = ref('')
  const attempt = ref(0)

  watch([() => toValue(code), () => session.user, ledgerRevision, attempt], async ([assetCode, owner], _, clean) => {
    let current = true
    clean(() => { current = false })
    asset.value = null
    error.value = assetCode ? '' : '缺少资产代码。'
    loading.value = Boolean(owner && assetCode)
    if (!owner || !assetCode) return
    try {
      const result = await fetchAssetDetail(assetCode)
      if (current) asset.value = result
    } catch (e) {
      if (current) error.value = e instanceof ApiError && e.status === 404 ? '找不到该资产。' : '资产详情读取失败，请重试。'
    } finally {
      if (current) loading.value = false
    }
  }, { immediate: true })

  return {
    asset, loading, error,
    prices: computed(() => asset.value?.prices),
    holdings: computed(() => asset.value?.holdings ?? null),
    recentTransactions: computed(() => asset.value?.recent_transactions ?? []),
    retry: () => { attempt.value++ },
  }
}
