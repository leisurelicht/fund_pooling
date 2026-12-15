import { computed, onMounted, onUnmounted, ref, shallowRef } from 'vue'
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
const catalog = new Map(ALL_COLUMNS.map(col => [col.key, col]))
const cardKeys = new Set<keyof Position>(['asset_name', 'venue', 'market_value', 'holding_gain_pct'])

interface StoredColumn {
  key: keyof Position
  visible: boolean
  /** 收益率未经选择时，桌面默认隐藏、卡片默认展示。旧版已保存的布尔值仍优先。 */
  useDefault?: boolean
}

function initial(col: ColumnDef): StoredColumn {
  const value = { key: col.key, visible: col.defaultVisible !== false }
  return col.key === 'holding_gain_pct' ? { ...value, useDefault: true } : value
}

function loadOrder(): StoredColumn[] {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? 'null')
    if (!Array.isArray(parsed)) return ALL_COLUMNS.map(initial)

    const merged: StoredColumn[] = []
    for (const item of parsed) {
      const key = item?.key
      if (!catalog.has(key) || typeof item.visible !== 'boolean' || merged.some(s => s.key === key)) continue
      merged.push(key === 'holding_gain_pct' && !item.visible && item.useDefault === true
        ? { key, visible: false, useDefault: true }
        : { key, visible: item.visible })
    }
    // 新增或缺失的列跟在定义中的前一列之后，保留其余桌面列的相对次序。
    for (const [i, col] of ALL_COLUMNS.entries()) {
      if (merged.some(s => s.key === col.key)) continue
      const previous = ALL_COLUMNS[i - 1]
      const at = previous ? merged.findIndex(s => s.key === previous.key) + 1 : 0
      merged.splice(at, 0, initial(col))
    }
    return merged
  } catch {
    return ALL_COLUMNS.map(initial)
  }
}

// 始终按桌面顺序保存，移动端只按固定定义读取开关。
const settings = shallowRef(loadOrder())
const saveFailed = ref(false)

function save(order: StoredColumn[]) {
  settings.value = order
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(order))
    saveFailed.value = false
  } catch {
    saveFailed.value = true
  }
}

/** 切回总览或其他标签页修改偏好时重新读取，避免移动端操作覆盖另一页的新顺序。 */
export function useColumnSync() {
  function sync(event: StorageEvent) {
    if (event.key !== STORAGE_KEY && event.key !== null) return
    if (event.storageArea !== window.localStorage) return
    settings.value = loadOrder()
    saveFailed.value = false
  }
  onMounted(() => {
    if (!saveFailed.value) settings.value = loadOrder()
    window.addEventListener('storage', sync)
  })
  onUnmounted(() => window.removeEventListener('storage', sync))
}

export function useColumnSettings(mobile = ref(false)) {
  const allColumns = computed(() => mobile.value
    ? ALL_COLUMNS
    : settings.value.map(item => catalog.get(item.key)!))

  function isVisible(key: keyof Position): boolean {
    const item = settings.value.find(s => s.key === key)
    return item?.useDefault ? mobile.value : item?.visible ?? false
  }

  const visibleColumns = computed(() => allColumns.value.filter(col =>
    isVisible(col.key) && (!mobile.value || cardKeys.has(col.key)),
  ))

  function toggle(key: keyof Position) {
    const visible = !isVisible(key)
    save(settings.value.map(item => item.key === key ? { key, visible } : item))
  }

  function reorder(fromKey: string, toKey: string) {
    if (mobile.value || fromKey === toKey) return
    const list = [...settings.value]
    const from = list.findIndex(item => item.key === fromKey)
    const to = list.findIndex(item => item.key === toKey)
    if (from < 0 || to < 0) return
    const [item] = list.splice(from, 1)
    list.splice(to, 0, item)
    save(list)
  }

  function reset() {
    // 手机的顺序本来就固定，只恢复显隐。桌面重置还原拖拽顺序。
    save(mobile.value ? settings.value.map(item => initial(catalog.get(item.key)!)) : ALL_COLUMNS.map(initial))
  }

  return { allColumns, visibleColumns, isVisible, toggle, reorder, reset, saveFailed }
}
