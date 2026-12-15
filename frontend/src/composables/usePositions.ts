import { computed, onBeforeUnmount, onMounted, reactive, ref, toRefs, watch, type Ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError } from '@/api/client'
import { fetchPositions } from '@/api/portfolio'
import { useListReturn } from './useListReturn'
import type { ChannelSubtotal, Position, PositionEmptyReason, PositionTotals } from '@/types/portfolio'

const SORT_FIELDS = {
  资产: 'asset_name',
  份额: 'shares',
  市值: 'market_value',
  持仓收益: 'holding_gain',
  收益率: 'holding_gain_pct',
  渠道: 'channel_name',
} as const

type SortColumn = keyof typeof SORT_FIELDS

function sortLabel(label: string): SortColumn | undefined {
  if (label === '收益') return '持仓收益'
  return Object.hasOwn(SORT_FIELDS, label) ? label as SortColumn : undefined
}

interface PositionQuery {
  sortColumn: SortColumn
  sortDir: 'asc' | 'desc'
  currentPage: number
  includeZero: boolean
  groupBy: 'asset' | 'channel'
}

const PAGE_SIZE = 20
function rowsPerPage(group: PositionQuery['groupBy']): number {
  return group === 'channel' ? 1 : PAGE_SIZE
}

function parameters(query: PositionQuery) {
  return {
    group: query.groupBy,
    ordering: (query.sortDir === 'desc' ? '-' : '') + SORT_FIELDS[query.sortColumn],
    include_zero: query.includeZero ? '1' : '0',
    page: String(query.currentPage),
  }
}

function parseQuery(raw: Record<string, unknown>): PositionQuery {
  const ordering = typeof raw.ordering === 'string' ? raw.ordering : ''
  const column = (Object.keys(SORT_FIELDS) as SortColumn[])
    .find(label => SORT_FIELDS[label] === ordering.replace(/^-/, ''))
  const oldLabel = typeof raw.sortColumn === 'string' ? sortLabel(raw.sortColumn) : undefined
  const page = typeof raw.page === 'string' && /^\d+$/.test(raw.page) ? Number(raw.page) : raw.page
  return {
    groupBy: raw.group === 'channel' ? 'channel' : 'asset',
    sortColumn: column ?? oldLabel ?? '市值',
    sortDir: (column ? !ordering.startsWith('-') : raw.sortDir === 'asc') ? 'asc' : 'desc',
    includeZero: raw.include_zero === true || raw.include_zero === '1' || raw.include_zero === 'true',
    currentPage: typeof page === 'number' && Number.isSafeInteger(page) && page > 0 ? page : 1,
  }
}

function sameView(a: PositionQuery, b: PositionQuery) {
  return a.currentPage === b.currentPage && a.groupBy === b.groupBy && a.includeZero === b.includeZero
    && a.sortColumn === b.sortColumn && a.sortDir === b.sortDir
}

/** 持仓视图只在请求成功后切换页码、排序及分组，使控件和服务端结果保持一致。 */
export function usePositions(tableScroller: Readonly<Ref<HTMLElement | null>>, summaryReady: () => boolean) {
  const route = useRoute()
  const router = useRouter()
  const { saved, restoreWhenReady } = useListReturn('positions', tableScroller, () => ({
    ...parameters(state), showMore: showMore.value, showReturnBasis: showReturnBasis.value,
  }))
  // 两个展开项都会改变首张持仓卡片的位置。首次渲染就恢复，避免定位后再播放展开动画。
  const showMore = ref(saved?.showMore === true)
  const showReturnBasis = ref(saved?.showReturnBasis === true)
  const urlFilters = ['group', 'ordering', 'include_zero', 'page'].some(key => key in route.query)
  const initial = parseQuery(urlFilters ? route.query : saved ?? {})
  const state = reactive<PositionQuery>({ ...initial })
  const positions = ref<Position[]>([])
  const channelGroups = ref<ChannelSubtotal[]>([])
  const totals = ref<PositionTotals | null>(null)
  const totalCount = ref(0)
  const emptyReason = ref<PositionEmptyReason>()
  const loading = ref(true)
  const error = ref<string | null>(null)
  const pageSize = computed(() => rowsPerPage(state.groupBy))
  const hasMore = computed(() => state.currentPage * pageSize.value < totalCount.value)

  let version = 0
  let pendingQuery: PositionQuery | undefined
  let failedQuery: PositionQuery | undefined
  let displayedQuery: PositionQuery | undefined
  async function load(query: PositionQuery, periodic = false): Promise<void> {
    const request = ++version
    pendingQuery = query
    loading.value = true
    // 轮询继续更新当前可见的数据，同时保留用户刚才翻页或排序失败的重试入口。
    const keepRetry = periodic && error.value && failedQuery && failedQuery !== query
    if (!keepRetry) {
      failedQuery = undefined
      error.value = null
    }
    try {
      const data = await fetchPositions({
        ...parameters(query),
        page_size: String(rowsPerPage(query.groupBy)),
      })
      if (version !== request) return
      displayedQuery = query
      Object.assign(state, query)
      channelGroups.value = data.channel_groups ?? []
      positions.value = data.results
      totals.value = data.totals
      totalCount.value = data.count
      emptyReason.value = data.empty_reason
      if (route.name === 'home' && !sameView(query, parseQuery(route.query))) {
        void router.replace({ query: { ...route.query, ...parameters(query) }, hash: route.hash })
      }
      if (keepRetry && failedQuery && failedQuery.groupBy === query.groupBy
          && failedQuery.includeZero === query.includeZero && failedQuery.sortColumn === query.sortColumn
          && failedQuery.sortDir === query.sortDir && failedQuery.currentPage > 1
          && (failedQuery.currentPage - 1) * rowsPerPage(query.groupBy) >= data.count) {
        // 该视图的最新计数已经证实，之前未能打开的页码不复存在。
        failedQuery = undefined
        error.value = null
      }
    } catch (e) {
      if (version !== request) return
      if (query.currentPage > 1 && e instanceof ApiError && e.status === 404) {
        await load({ ...query, currentPage: 1 }, periodic)
        return
      }
      if (!keepRetry) {
        failedQuery = query
        error.value = e instanceof ApiError && e.status < 500
          ? e.message
          : '持仓数据暂时无法加载，请重试。'
      }
    } finally {
      if (version === request) {
        loading.value = false
        pendingQuery = undefined
      }
    }
  }

  function retry() {
    return load(failedQuery ?? displayedQuery ?? { ...state })
  }

  function refresh(periodic = false) {
    if (periodic && loading.value) return
    return load(pendingQuery ?? displayedQuery ?? failedQuery ?? { ...state }, periodic)
  }

  function setSort(label: string) {
    const column = sortLabel(label)
    if (column) {
      return load({
        ...state,
        currentPage: 1,
        sortColumn: column,
        sortDir: state.sortColumn === column && state.sortDir === 'desc' ? 'asc' : 'desc',
      })
    }
  }

  function setPage(page: number) {
    if (page > 0) return load({ ...state, currentPage: page })
  }

  function setIncludeZero(show: boolean) {
    return load({ ...state, currentPage: 1, includeZero: show })
  }

  function setGroupBy(group: PositionQuery['groupBy']) {
    return load({ ...state, currentPage: 1, groupBy: group })
  }

  onBeforeUnmount(() => { version++ })
  onMounted(() => load(initial))
  watch(() => route.query, query => {
    if (route.name !== 'home') return
    const next = parseQuery(query)
    if (!sameView(next, pendingQuery ?? state)) void load(next)
  })
  if (!urlFilters || saved?.fullPath) {
    restoreWhenReady(() => loading.value || error.value || !summaryReady() ? undefined : sameView(state, initial))
  }

  return {
    ...toRefs(state), positions, channelGroups, pageSize, totals, loading, error, totalCount, emptyReason,
    hasMore, setSort, setPage, setIncludeZero, setGroupBy, retry, refresh, showMore, showReturnBasis,
  }
}
