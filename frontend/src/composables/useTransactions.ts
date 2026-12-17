import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError } from '@/api/client'
import { fetchPending, fetchTransactions, PENDING_PAGE_SIZE } from '@/api/transactions'
import { ledgerRevision } from '@/stores/ledger'
import type { TransactionsResponse } from '@/types/transactions'

const FILTER_KEYS = ['type', 'source', 'date_from', 'date_to', 'status', 'asset_code', 'channel_id', 'venue'] as const
type FilterKey = typeof FILTER_KEYS[number]
type QueryKey = FilterKey | 'ordering' | 'page' | 'page_size'

// Emit canonical decimal integers before loading a bookmarked page. Other numeric
// spellings (such as 1e1 or 10.0) are invalid page sizes for the Django paginator.
function pageParameter(raw: unknown, key: 'page' | 'page_size'): string | undefined {
  if (key === 'page' && raw === 'last') return raw
  if (typeof raw !== 'string' || !/^\+?\d+$/.test(raw.trim())) return undefined
  const value = Number(raw)
  if (value < 1) return undefined
  if (key === 'page_size') return value === 20 ? undefined : String(Math.min(value, 100))
  return value > 1 && Number.isSafeInteger(value) ? String(value) : undefined
}

export function useTransactions() {
  const route = useRoute()
  const router = useRouter()
  const result = ref<TransactionsResponse | null>(null)
  const loading = ref(true)
  const error = ref('')
  let version = 0

  const params = computed(() => {
    const values: Record<string, string> = {}
    for (const key of [...FILTER_KEYS, 'ordering', 'page', 'page_size']) {
      const raw = route.query[key]
      if (typeof raw === 'string' && raw) values[key] = raw
    }
    // Asset detail links use ?asset=… while saved filters and the API use asset_code.
    const asset = route.query.asset
    if (!values.asset_code && typeof asset === 'string' && asset) values.asset_code = asset
    return values
  })
  const pageSize = computed(() => Number(params.value.page_size) || 20)
  const ordering = computed(() => params.value.ordering || '-trade_date')
  const pageCount = computed(() => Math.ceil((result.value?.count || 0) / pageSize.value))
  const page = computed(() => params.value.page === 'last' ? pageCount.value : Number(params.value.page) || 1)
  const pageNumbers = computed(() => {
    const count = pageCount.value
    const start = Math.max(1, Math.min(page.value - 1, count - 2))
    return [...new Set([1, start, start + 1, start + 2, count])]
      .filter(n => n > 0 && n <= count).sort((a, b) => a - b)
  })

  function setParam(key: QueryKey, value: string) {
    const query = { ...route.query }
    if (key === 'asset_code') delete query.asset
    if (key !== 'page') delete query.page
    if (!value || (key === 'page' && value === '1') || (key === 'ordering' && value === '-trade_date')) {
      delete query[key]
    } else {
      query[key] = value
    }
    return router.push({ query })
  }

  function setDates(from: string, to: string) {
    const query = { ...route.query }
    delete query.page
    if (from && to) {
      query.date_from = from
      query.date_to = to
    } else {
      delete query.date_from
      delete query.date_to
    }
    return router.push({ query, hash: route.hash })
  }

  function reset() {
    const query = { ...route.query }
    delete query.asset
    for (const key of Object.keys(params.value)) delete query[key]
    return router.push({ query })
  }

  async function load() {
    const current = ++version
    loading.value = true
    error.value = ''
    result.value = null
    try {
      const response = await fetchTransactions({ ...params.value, page_size: String(pageSize.value) })
      if (current === version) result.value = response
    } catch (e) {
      if (current !== version) return
      if (e instanceof ApiError && e.status === 404 && Number(params.value.page) > 1) {
        await router.replace({ query: { ...route.query, page: 'last' }, hash: route.hash })
        return
      }
      error.value = e instanceof Error ? e.message : '交易记录加载失败'
    } finally {
      if (current === version) loading.value = false
    }
  }

  watch([() => route.query, ledgerRevision], () => {
    if (route.name !== 'transactions') return
    const query = { ...route.query }
    let changed = false
    for (const key of ['page', 'page_size'] as const) {
      const normalized = pageParameter(query[key], key)
      if (normalized === query[key]) continue
      changed = true
      if (normalized === undefined) delete query[key]
      else query[key] = normalized
    }
    if (changed) void router.replace({ query, hash: route.hash })
    else void load()
  }, { immediate: true })
  onBeforeUnmount(() => { version++ })
  return { result, loading, error, params, page, pageSize, ordering, pageNumbers, load, setParam, setDates, reset }
}

export function usePendingTransactions(initialPage = 1) {
  const result = ref<TransactionsResponse | null>(null)
  const page = ref(1)
  const loading = ref(false)
  const error = ref('')
  const remaining = computed(() => Math.max(0, (result.value?.count ?? 0) - page.value * PENDING_PAGE_SIZE))
  let requested: number | 'last' = initialPage
  let version = 0

  async function load(target: number | 'last' = requested): Promise<void> {
    const current = ++version
    requested = target
    loading.value = true
    error.value = ''
    try {
      const response = await fetchPending({ page: String(target) })
      if (current !== version) return
      result.value = response
      page.value = target === 'last' ? Math.max(1, Math.ceil(response.count / PENDING_PAGE_SIZE)) : target
      requested = page.value
    } catch (e) {
      if (current !== version) return
      if (e instanceof ApiError && e.status === 404 && typeof target === 'number' && target > 1) {
        // A confirmation can remove the last row on this page.
        await load('last')
        return
      }
      result.value = null
      error.value = e instanceof Error ? e.message : '待确认交易加载失败'
    } finally {
      if (current === version) loading.value = false
    }
  }

  watch(ledgerRevision, () => { void load() }, { immediate: true })
  onBeforeUnmount(() => { version++ })
  return { result, page, remaining, loading, error, load }
}
