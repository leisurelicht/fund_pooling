import { ref, watch, type MaybeRefOrGetter, toValue } from 'vue'
import { fetchAssetPrices } from '@/api/portfolio'
import type { AssetPriceKind, PricePoint } from '@/types/portfolio'
import { priceDateRange, type PriceRange } from '@/components/asset-detail/priceChart'

export function useAssetPrices(
  code: MaybeRefOrGetter<string>,
  kind: MaybeRefOrGetter<AssetPriceKind>,
  range: MaybeRefOrGetter<PriceRange>,
) {
  const prices = ref<PricePoint[]>([])
  const loading = ref(false)
  const error = ref('')
  let requestId = 0

  async function load(): Promise<void> {
    const id = ++requestId
    loading.value = true
    error.value = ''
    const selectedRange = toValue(range)
    const dates = priceDateRange(selectedRange)
    try {
      const result = await fetchAssetPrices(toValue(code), { kind: toValue(kind), ...dates })
      if (id === requestId) prices.value = result
    } catch (cause) {
      if (id === requestId) error.value = cause instanceof Error ? cause.message : '价格读取失败'
    } finally {
      if (id === requestId) loading.value = false
    }
  }

  watch(() => [toValue(code), toValue(kind), toValue(range)], () => { void load() }, { immediate: true })
  return { prices, loading, error, retry: load }
}
