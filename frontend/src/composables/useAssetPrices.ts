import { ref, shallowRef, toValue, watch, type MaybeRefOrGetter } from 'vue'
import { fetchAssetPrices } from '@/api/portfolio'
import type { ChartPriceKind, PricePoint } from '@/types/portfolio'
import { shanghaiDate } from '@/utils/date'

export type PriceRange = 1 | 3 | 12 | 'all'

export function priceInterval(range: PriceRange, to = shanghaiDate()) {
  if (range === 'all') return { from: '0001-01-01', to }
  // Clamp to the last day of shorter months (March 31 → February 28/29).
  const start = new Date(to)
  const day = start.getUTCDate()
  start.setUTCMonth(start.getUTCMonth() - range + 1, 0)
  start.setUTCDate(Math.min(day, start.getUTCDate()))
  return { from: start.toISOString().slice(0, 10), to }
}

export function useAssetPrices(
  code: MaybeRefOrGetter<string>, kind: MaybeRefOrGetter<ChartPriceKind>, range: MaybeRefOrGetter<PriceRange>,
) {
  const points = shallowRef<PricePoint[]>([])
  const loading = ref(false)
  const error = ref('')
  const attempt = ref(0)

  watch([() => toValue(code), () => toValue(kind), () => toValue(range), attempt], async ([asset, series, months], _, clean) => {
    let current = true
    clean(() => { current = false })
    points.value = []
    error.value = ''
    loading.value = Boolean(asset)
    if (!asset) return
    try {
      const result = await fetchAssetPrices(asset, { kind: series, ...priceInterval(months) })
      if (current) points.value = result
    } catch {
      if (current) error.value = '价格数据读取失败，请重试。'
    } finally {
      if (current) loading.value = false
    }
  }, { immediate: true })

  return { points, loading, error, retry: () => { attempt.value++ } }
}
