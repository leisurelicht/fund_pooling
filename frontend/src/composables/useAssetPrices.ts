import { computed, ref, shallowRef, toValue, watch, type MaybeRefOrGetter } from 'vue'
import { ApiError } from '@/api/client'
import { createAssetPrice, deleteAssetPrice, fetchAssetPriceList, fetchAssetPrices } from '@/api/marketData'
import { snapshotRevision, trackQuoteWrite } from '@/composables/useSnapshotRebuild'
import type { AssetPrice, ChartPriceKind, PricePoint } from '@/types/marketData'
import type { AssetDetail } from '@/types/portfolio'
import { shanghaiDate } from '@/utils/date'

export type PriceRange = 1 | 3 | 12 | 'all'

// A receipt can arrive after the user has left the asset and opened it again.
// Invalidate matching readers only. Each keeps its own range and failure state.
const changedPrice = shallowRef<{ code: string }>()

export function onPriceChange(code: MaybeRefOrGetter<string>, refresh: () => void) {
  // A background replay can fill more than one series, including the valuation FX rate.
  watch(snapshotRevision, refresh)
  watch(changedPrice, change => {
    if (change?.code === toValue(code)) refresh()
  }, { flush: 'sync' })
}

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
  onPriceChange(code, () => { attempt.value++ })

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

export function priceListInterval(to: string) {
  const from = new Date(to)
  from.setUTCDate(from.getUTCDate() - 29)
  return { from: from.getUTCFullYear() < 1 ? '0001-01-01' : from.toISOString().slice(0, 10), to }
}

export function useAssetPriceList(asset: () => AssetDetail) {
  const through = ref(shanghaiDate())
  const interval = computed(() => priceListInterval(through.value))
  const attempt = ref(0)
  const loading = ref(false)
  const error = ref('')
  const records = shallowRef<AssetPrice[] | null>(null)
  const rows = computed(() => records.value ?? Object.values(asset().prices).flat()
    .sort((a, b) => b.date.localeCompare(a.date) || a.kind.localeCompare(b.kind)))

  function retry() { attempt.value++ }
  onPriceChange(() => asset().code, retry)

  // Initially use all three series included with the detail. Older windows
  // and refreshes after a write also include IOPV, unlike the chart API.
  watch([() => asset().code, interval, attempt], async ([code, bounds], _, clean) => {
    let current = true
    clean(() => { current = false })
    loading.value = true
    error.value = ''
    records.value = []
    try {
      const result = await fetchAssetPriceList(code, bounds)
      if (current) records.value = result
    } catch {
      if (current) error.value = '价格记录读取失败，请重试。'
    } finally {
      if (current) loading.value = false
    }
  })

  async function write(input: Omit<AssetPrice, 'source'>, remove: boolean) {
    const code = asset().code
    try {
      const request = remove ? deleteAssetPrice(code, input) : createAssetPrice(code, input)
      if (input.kind === 'iopv') await request
      else await trackQuoteWrite<AssetPrice | void>(request)
    } catch (e) {
      if (e instanceof ApiError && e.status < 500) {
        if (e.status === 404 || e.status === 409) changedPrice.value = { code }
        throw e
      }
      changedPrice.value = { code }
      throw new Error('未收到操作结果，请先核对价格记录。')
    }
    if (!remove && code === asset().code && (input.date < interval.value.from || input.date > interval.value.to)) {
      through.value = input.date
    }
    changedPrice.value = { code }
  }

  return {
    rows, through, interval, loading, error, retry,
    createPrice: (input: Omit<AssetPrice, 'source'>) => write(input, false),
    deletePrice: (row: AssetPrice) => write(row, true),
  }
}
