import { computed, ref, toValue, watch, type MaybeRefOrGetter } from 'vue'
import { ApiError } from '@/api/client'
import { fetchAssetDetail } from '@/api/portfolio'
import { session } from '@/auth/session'
import { onPriceChange } from '@/composables/useAssetPrices'
import { ledgerRevision } from '@/stores/ledger'
import type { AssetDetail } from '@/types/portfolio'

export function useAssetDetail(code: MaybeRefOrGetter<string>) {
  const asset = ref<AssetDetail | null>(null)
  const loading = ref(false)
  const error = ref('')
  const attempt = ref(0)
  onPriceChange(code, () => { attempt.value++ })

  watch([() => toValue(code), () => session.user, ledgerRevision, attempt], async ([assetCode, owner], previous, clean) => {
    let current = true
    clean(() => { current = false })
    // Keep the selected chart and price-list window mounted during a refresh.
    if (assetCode !== previous[0] || owner !== previous[1]) asset.value = null
    error.value = assetCode ? '' : '缺少资产代码。'
    loading.value = Boolean(owner && assetCode && !asset.value)
    if (!owner || !assetCode) return
    try {
      const result = await fetchAssetDetail(assetCode)
      if (current) asset.value = result
    } catch (e) {
      if (!current) return
      if (e instanceof ApiError && (e.status === 403 || e.status === 404)) asset.value = null
      error.value = e instanceof ApiError && e.status === 404 ? '找不到该资产。'
        : asset.value ? '资产详情刷新失败，报价与持仓可能尚未更新。' : '资产详情读取失败，请重试。'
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
