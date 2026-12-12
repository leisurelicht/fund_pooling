import { computed, nextTick, onBeforeUnmount, onMounted, ref, type Ref } from 'vue'
import { ApiError } from '@/api/client'
import { fetchPositions } from '@/api/portfolio'
import type { ChannelSubtotal, Position, PositionTotals } from '@/types/portfolio'

/** 可排序的列名（对应服务端 ordering 白名单）。 */
type SortableColumn =
  | 'asset_name'
  | 'shares'
  | 'market_value'
  | 'holding_gain'
  | 'holding_gain_pct'
  | 'channel_name'

const SORT_LABEL_TO_KEY: Record<string, SortableColumn> = {
  '资产': 'asset_name',
  '份额': 'shares',
  '市值': 'market_value',
  '持仓收益': 'holding_gain',
  '收益': 'holding_gain',
  '收益率': 'holding_gain_pct',
  '渠道': 'channel_name',
}

/** 每页条数。 */
const PAGE_SIZE = 20

/**
 * 持仓列表的数据与交互状态。
 *
 * 排序与分页全部走服务端；暴露 `setSort` 切换排序列，`setPage` 翻页。
 * 挂载时从 sessionStorage 恢复筛选 / 排序 / 页码。
 *
 * ```vue
 * <script setup lang="ts">
 * const { positions, totals, setSort, setPage, refresh } = usePositions(tableScroller)
 * </script>
 * ```
 */
export function usePositions(tableScroller: Readonly<Ref<HTMLElement | null>>) {
  const positions = ref<Position[]>([])
  const channelGroups = ref<ChannelSubtotal[]>([])
  const totals = ref<PositionTotals | null>(null)
  const loading = ref(true)
  const error = ref<string | null>(null)

  /** 当前排序列标签（UI 用）。 */
  const sortColumn = ref<string>('市值')
  /** 'asc' | 'desc'。 */
  const sortDir = ref<'asc' | 'desc'>('desc')
  /** 当前页码（1-based）。 */
  const currentPage = ref(1)
  /** 总条数（来自服务端 count）。 */
  const totalCount = ref(0)

  /** 是否还有更多页。 */
  const hasMore = computed(() => {
    return currentPage.value * pageSize.value < totalCount.value
  })

  /** 是否展示已清仓持仓（include_zero 参数）。 */
  const includeZero = ref(false)

  /** 分组方式：asset（按资产）或 channel（按渠道）。 */
  const groupBy = ref<'asset' | 'channel'>('asset')

  const pageSize = computed(() => groupBy.value === 'channel' ? 1 : PAGE_SIZE)

  /**
   * 根据当前排序与页码构建请求参数。
   */
  function buildParams(): Record<string, string> {
    const key = SORT_LABEL_TO_KEY[sortColumn.value]
    const ordering = key ? (sortDir.value === 'desc' ? `-${key}` : key) : '-market_value'
    return {
      ordering,
      page: String(currentPage.value),
      page_size: String(pageSize.value),
      include_zero: includeZero.value ? '1' : '0',
      group: groupBy.value,
    }
  }

  /**
   * 从 sessionStorage 恢复上次状态（筛选 / 排序 / 页码）。
   * 写入逻辑在 06-asset-detail 步 7，本步只做读取。
   */
  function restoreState(): { scrollTop?: number; tableScrollTop?: number } {
    try {
      const raw = sessionStorage.getItem('portfolio-positions-state')
      if (!raw) return {}
      const saved = JSON.parse(raw) as {
        sortColumn?: string
        sortDir?: 'asc' | 'desc'
        page?: number
        group?: 'asset' | 'channel'
        ordering?: string
        include_zero?: boolean | string
        scrollTop?: number
        tableScrollTop?: number
      }
      if (saved.sortColumn && Object.hasOwn(SORT_LABEL_TO_KEY, saved.sortColumn)) {
        sortColumn.value = saved.sortColumn
      }
      if (saved.sortDir === 'asc' || saved.sortDir === 'desc') {
        sortDir.value = saved.sortDir
      }
      if (typeof saved.ordering === 'string') {
        const key = saved.ordering.replace(/^-/, '')
        const column = Object.keys(SORT_LABEL_TO_KEY).find(label => SORT_LABEL_TO_KEY[label] === key)
        if (column) {
          sortColumn.value = column
          sortDir.value = saved.ordering.startsWith('-') ? 'desc' : 'asc'
        }
      }
      if (saved.group === 'asset' || saved.group === 'channel') groupBy.value = saved.group
      includeZero.value = [true, '1', 'true'].includes(saved.include_zero ?? false)
      if (typeof saved.page === 'number' && Number.isSafeInteger(saved.page) && saved.page > 0) {
        currentPage.value = saved.page
      }
      return saved
    } catch {
      // sessionStorage 数据损坏，忽略
      return {}
    }
  }

  /**
   * 请求服务端并更新本地状态。
   */
  let requestVersion = 0
  async function refresh(restorePage = false): Promise<void> {
    const version = ++requestVersion
    try {
      loading.value = true
      error.value = null
      const data = await fetchPositions(buildParams())
      if (version !== requestVersion) return
      channelGroups.value = data.channel_groups ?? []
      positions.value = data.results
      totals.value = data.totals
      totalCount.value = data.count
    } catch (e) {
      if (version !== requestVersion) return
      if (restorePage && currentPage.value > 1 && e instanceof ApiError && e.status === 404) {
        currentPage.value = 1
        await refresh()
        return
      }
      error.value = e instanceof Error ? e.message : '加载持仓数据失败'
    } finally {
      if (version === requestVersion) loading.value = false
    }
  }

  /**
   * 切换排序列。
   *
   * 点击当前活动列时反转方向；点击其他列时降序排列。
   */
  function setSort(column: string): void {
    if (!Object.hasOwn(SORT_LABEL_TO_KEY, column)) return
    if (sortColumn.value === column) {
      sortDir.value = sortDir.value === 'desc' ? 'asc' : 'desc'
    } else {
      sortColumn.value = column
      sortDir.value = 'desc'
    }
    currentPage.value = 1
    refresh()
  }

  /**
   * 翻到指定页。
   */
  function setPage(page: number): void {
    if (page < 1) return
    currentPage.value = page
    refresh()
  }

  /** 切换是否显示已清仓持仓。 */
  function setIncludeZero(show: boolean): void {
    includeZero.value = show
    currentPage.value = 1
    refresh()
  }

  /** 切换分组方式。 */
  function setGroupBy(group: 'asset' | 'channel'): void {
    groupBy.value = group
    currentPage.value = 1
    refresh()
  }

  // 挂载时恢复状态并拉取
  onBeforeUnmount(() => { requestVersion++ })
  onMounted(async () => {
    const saved = restoreState()
    const version = requestVersion + 1
    await refresh(true)
    await nextTick()
    if (version !== requestVersion || error.value) return
    if (typeof saved.scrollTop === 'number' && Number.isFinite(saved.scrollTop)) {
      window.scrollTo(0, saved.scrollTop)
    }
    if (tableScroller.value && typeof saved.tableScrollTop === 'number' && Number.isFinite(saved.tableScrollTop)) {
      tableScroller.value.scrollTop = saved.tableScrollTop
    }
  })

  return {
    positions,
    channelGroups,
    pageSize,
    totals,
    loading,
    error,
    sortColumn,
    sortDir,
    currentPage,
    totalCount,
    hasMore,
    includeZero,
    groupBy,
    setSort,
    setPage,
    setIncludeZero,
    setGroupBy,
    refresh,
  }
}
