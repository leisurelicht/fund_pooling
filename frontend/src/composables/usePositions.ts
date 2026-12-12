import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, toRefs, type Ref } from 'vue'
import { ApiError } from '@/api/client'
import { fetchPositions } from '@/api/portfolio'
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

/** 持仓视图只在请求成功后切换页码、排序及分组，使控件和服务端结果保持一致。 */
export function usePositions(tableScroller: Readonly<Ref<HTMLElement | null>>) {
  const state = reactive<PositionQuery>({
    sortColumn: '市值', sortDir: 'desc', currentPage: 1, includeZero: false, groupBy: 'asset',
  })
  const positions = ref<Position[]>([])
  const channelGroups = ref<ChannelSubtotal[]>([])
  const totals = ref<PositionTotals | null>(null)
  const totalCount = ref(0)
  const emptyReason = ref<PositionEmptyReason>()
  const loading = ref(true)
  const error = ref<string | null>(null)
  const pageSize = computed(() => rowsPerPage(state.groupBy))
  const hasMore = computed(() => state.currentPage * pageSize.value < totalCount.value)

  /** 06 步 7 负责写入；此处兼容历史标签与接口 ordering。 */
  function restoreState(): { scrollTop?: number; tableScrollTop?: number } {
    try {
      const raw = sessionStorage.getItem('portfolio-positions-state')
      if (!raw) return {}
      const saved = JSON.parse(raw) as {
        sortColumn?: string; sortDir?: string; ordering?: string; group?: string
        include_zero?: boolean | string; page?: number; scrollTop?: number; tableScrollTop?: number
      }
      if (typeof saved.sortColumn === 'string') {
        state.sortColumn = sortLabel(saved.sortColumn) ?? state.sortColumn
      }
      if (saved.sortDir === 'asc' || saved.sortDir === 'desc') state.sortDir = saved.sortDir
      if (typeof saved.ordering === 'string') {
        const key = saved.ordering.replace(/^-/, '')
        const column = (Object.keys(SORT_FIELDS) as SortColumn[]).find(label => SORT_FIELDS[label] === key)
        if (column) {
          state.sortColumn = column
          state.sortDir = saved.ordering.startsWith('-') ? 'desc' : 'asc'
        }
      }
      if (saved.group === 'asset' || saved.group === 'channel') state.groupBy = saved.group
      state.includeZero = [true, '1', 'true'].includes(saved.include_zero ?? false)
      if (typeof saved.page === 'number' && Number.isSafeInteger(saved.page) && saved.page > 0) state.currentPage = saved.page
      return saved
    } catch {
      return {}
    }
  }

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
        ordering: (query.sortDir === 'desc' ? '-' : '') + SORT_FIELDS[query.sortColumn],
        page: String(query.currentPage),
        page_size: String(rowsPerPage(query.groupBy)),
        include_zero: query.includeZero ? '1' : '0',
        group: query.groupBy,
      })
      if (version !== request) return
      displayedQuery = query
      Object.assign(state, query)
      channelGroups.value = data.channel_groups ?? []
      positions.value = data.results
      totals.value = data.totals
      totalCount.value = data.count
      emptyReason.value = data.empty_reason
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
  onMounted(async () => {
    const saved = restoreState()
    const initialRequest = version + 1
    await load({ ...state })
    await nextTick()
    if (version !== initialRequest || error.value) return
    if (typeof saved.scrollTop === 'number' && Number.isFinite(saved.scrollTop)) {
      window.scrollTo(0, saved.scrollTop)
    }
    if (tableScroller.value && typeof saved.tableScrollTop === 'number' && Number.isFinite(saved.tableScrollTop)) {
      tableScroller.value.scrollTop = saved.tableScrollTop
    }
  })

  return {
    ...toRefs(state), positions, channelGroups, pageSize, totals, loading, error, totalCount, emptyReason,
    hasMore, setSort, setPage, setIncludeZero, setGroupBy, retry, refresh,
  }
}
