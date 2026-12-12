import { computed, ref, watch } from 'vue'
import type { Position } from '@/types/portfolio'

// ---------------------------------------------------------------------------
// 类型定义（与 PositionTable 共享的列元数据）
// ---------------------------------------------------------------------------

export type ColumnFormat = 'text' | 'money' | 'signedMoney' | 'pct' | 'capsule' | 'shares' | 'days' | 'unitPrice' | 'weight'

export interface ColumnDef {
  key: keyof Position
  label: string
  sortable: boolean
  align: 'left' | 'right'
  format: ColumnFormat
  /** 合计行是否渲染此列；默认 true。设为 false 时仅表头/数据行有该列，合计行留空对齐。 */
  totals?: boolean
  /** 是否默认可见；默认 true。 */
  defaultVisible?: boolean
}

// ---------------------------------------------------------------------------
// 默认九列；其余列可在列设置中启用。
// ---------------------------------------------------------------------------

const ALL_COLUMNS: ColumnDef[] = [
  { key: 'asset_name', label: '资产', sortable: true, align: 'left', format: 'text' },
  { key: 'asset_type', label: '类型', sortable: false, align: 'left', format: 'text' },
  { key: 'channel_name', label: '渠道', sortable: true, align: 'left', format: 'text' },
  { key: 'venue', label: '场所', sortable: false, align: 'left', format: 'capsule' },
  { key: 'shares', label: '份额', sortable: true, align: 'right', format: 'shares' },
  { key: 'cost_per_share', label: '成本价', sortable: false, align: 'right', format: 'unitPrice', totals: false },
  { key: 'latest_price', label: '价格', sortable: false, align: 'right', format: 'unitPrice' },
  { key: 'market_value', label: '市值', sortable: true, align: 'right', format: 'money' },
  { key: 'holding_gain', label: '持仓收益', sortable: true, align: 'right', format: 'signedMoney' },
  { key: 'asset_code', label: '基金代码', sortable: false, align: 'left', format: 'text', totals: false, defaultVisible: false },
  { key: 'currency', label: '币种', sortable: false, align: 'left', format: 'text', defaultVisible: false },
  { key: 'holding_gain_pct', label: '收益率', sortable: true, align: 'right', format: 'pct', defaultVisible: false },
  { key: 'cumulative_gain_pct', label: '自建账起累计收益率', sortable: false, align: 'right', format: 'pct', totals: false, defaultVisible: false },
  { key: 'remaining_cost', label: '成本', sortable: false, align: 'right', format: 'money', defaultVisible: false },
  { key: 'realized_gain', label: '已实现收益', sortable: false, align: 'right', format: 'signedMoney', defaultVisible: false },
  { key: 'holding_days', label: '天数', sortable: false, align: 'right', format: 'days', defaultVisible: false },
  { key: 'weight', label: '占比', sortable: false, align: 'right', format: 'weight', defaultVisible: false },
  { key: 'fee_total', label: '累计手续费', sortable: false, align: 'right', format: 'money', defaultVisible: false },
]

const STORAGE_KEY = 'portfolio-columns'

// ---------------------------------------------------------------------------
// 持久化结构：只存 key + visible，顺序即拖拽顺序
// ---------------------------------------------------------------------------

interface StoredColumn {
  key: keyof Position
  visible: boolean
}

function defaultOrder(): StoredColumn[] {
  return ALL_COLUMNS.map((c) => ({ key: c.key, visible: c.defaultVisible !== false }))
}

function loadOrder(): StoredColumn[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return defaultOrder()
    const parsed: StoredColumn[] = JSON.parse(raw)
    if (!Array.isArray(parsed) || parsed.length === 0) return defaultOrder()
    // 只保留 catalog 中存在的 key，忽略已下线的 key
    const knownKeys = new Set(ALL_COLUMNS.map((c) => c.key))
    const merged = parsed.filter((s) => knownKeys.has(s.key))
    // 新增的列按 catalog 顺序插到「前一个已存在的列」之后，
    // 而不是一律追加到末尾——否则老用户新增的列会跑到表格最右端。
    for (let i = 0; i < ALL_COLUMNS.length; i++) {
      const col = ALL_COLUMNS[i]
      if (merged.some((s) => s.key === col.key)) continue
      let insertAt = 0
      for (let j = i - 1; j >= 0; j--) {
        const prevIdx = merged.findIndex((s) => s.key === ALL_COLUMNS[j].key)
        if (prevIdx !== -1) {
          insertAt = prevIdx + 1
          break
        }
      }
      merged.splice(insertAt, 0, {
        key: col.key,
        visible: col.defaultVisible !== false,
      })
    }
    return merged
  } catch {
    return defaultOrder()
  }
}

function saveOrder(order: StoredColumn[]): void {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(order))
}

// ---------------------------------------------------------------------------
// 模块级单例状态（所有调用方共享同一份响应式数据）
// ---------------------------------------------------------------------------

const settings = ref<StoredColumn[]>(loadOrder())

// 持久化：任何调用方修改 settings 都会自动写回 localStorage
watch(
  settings,
  (val) => saveOrder(val),
  { deep: true },
)

// ---------------------------------------------------------------------------
// Composable
// ---------------------------------------------------------------------------

/**
 * 持仓表格的列可见性与排序状态。
 *
 * 可在多个组件内调用，所有调用方共享同一份模块级响应式状态。
 * 列定义从内部的静态 catalog 读取，ColumnDef 对象引用稳定。
 *
 * ```ts
 * const { allColumns, visibleColumns, settings, toggle, reorder, reset } = useColumnSettings()
 * ```
 */
export function useColumnSettings() {
  /** ColumnSettings 面板里展示的完整列表（按用户顺序排列）。 */
  const allColumns = computed<ColumnDef[]>(() => {
    const map = new Map(ALL_COLUMNS.map((c) => [c.key, c]))
    return settings.value
      .map((s) => map.get(s.key))
      .filter((c): c is ColumnDef => c !== undefined)
  })

  /** PositionTable 实际渲染的可见列（按顺序 + 只含 visible 的）。 */
  const visibleColumns = computed<ColumnDef[]>(() => {
    return allColumns.value.filter((c) => {
      const s = settings.value.find((x) => x.key === c.key)
      return s ? s.visible : false
    })
  })

  /** 切换单列可见性。 */
  function toggle(key: string): void {
    const idx = settings.value.findIndex((s) => s.key === key)
    if (idx === -1) return
    settings.value[idx] = { ...settings.value[idx], visible: !settings.value[idx].visible }
  }

  /** 拖拽排序：将 ``fromKey`` 移到 ``toKey`` 的位置。 */
  function reorder(fromKey: string, toKey: string): void {
    const list = [...settings.value]
    const fromIdx = list.findIndex((s) => s.key === fromKey)
    const toIdx = list.findIndex((s) => s.key === toKey)
    if (fromIdx === -1 || toIdx === -1 || fromIdx === toIdx) return
    const [item] = list.splice(fromIdx, 1)
    list.splice(toIdx, 0, item)
    settings.value = list
  }

  /** 恢复默认顺序与可见性。 */
  function reset(): void {
    settings.value = defaultOrder()
  }

  return { allColumns, visibleColumns, settings, toggle, reorder, reset }
}