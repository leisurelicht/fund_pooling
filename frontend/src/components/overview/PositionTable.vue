<script setup lang="ts">
import { computed, ref, useTemplateRef } from 'vue'
import { useRouter } from 'vue-router'
import { usePositions } from '@/composables/usePositions'
import { useColumnSettings } from '@/composables/useColumnSettings'
import type { ColumnDef } from '@/composables/useColumnSettings'
import EmptyState from '@/components/shared/EmptyState.vue'
import ColumnSettings from '@/components/overview/ColumnSettings.vue'
import type { Position } from '@/types/portfolio'

const router = useRouter()
const tableScroller = useTemplateRef<HTMLElement>('tableScroller')
const {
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
} = usePositions(tableScroller)
defineExpose({ refresh })

const { visibleColumns: selectedColumns } = useColumnSettings()
const visibleColumns = computed(() => groupBy.value === 'channel'
  ? selectedColumns.value.filter(col => col.key !== 'channel_name')
  : selectedColumns.value)

/** 列设置面板开关。 */
const colsOpen = ref(false)

// ---------------------------------------------------------------------------
// 格式化工具
// ---------------------------------------------------------------------------

const currencyFormatter = new Intl.NumberFormat('zh-CN', {
  style: 'currency',
  currency: 'CNY',
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
})

const shareFormatter = new Intl.NumberFormat('zh-CN', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 4,
})

function fmtMoney(val: string | null | undefined): string {
  if (val == null || val === '') return '--'
  const num = Number(val)
  if (Number.isNaN(num)) return '--'
  return currencyFormatter.format(num)
}

function fmtSignedMoney(val: string | null | undefined): string {
  if (val == null || val === '') return '--'
  const num = Number(val)
  if (Number.isNaN(num)) return '--'
  const prefix = num > 0 ? '+' : ''
  return `${prefix}${currencyFormatter.format(num)}`
}

function fmtPct(val: string | null | undefined): string {
  if (val == null || val === '') return '--'
  const num = Number(val)
  if (Number.isNaN(num)) return '--'
  const prefix = num > 0 ? '+' : ''
  return `${prefix}${num.toFixed(2)}%`
}

function fmtShares(val: string | null | undefined): string {
  if (val == null || val === '') return '--'
  const num = Number(val)
  if (Number.isNaN(num)) return '--'
  return shareFormatter.format(num)
}

function venueLabel(venue: string): string {
  return venue === 'exchange' ? '场内' : '场外'
}

// ---------------------------------------------------------------------------
// 涨跌三编码：颜色 + 正负号 + 箭头
// ---------------------------------------------------------------------------

function gainClass(val: string | null | undefined): string {
  if (val == null || val === '') return ''
  const num = Number(val)
  if (Number.isNaN(num)) return ''
  if (num > 0) return 'pt__gain--up'
  if (num < 0) return 'pt__gain--down'
  return ''
}

function gainArrow(val: string | null | undefined): string {
  if (val == null || val === '') return ''
  const num = Number(val)
  if (Number.isNaN(num)) return ''
  if (num > 0) return ' ↑'
  if (num < 0) return ' ↓'
  return ''
}

// ---------------------------------------------------------------------------
// 单元格渲染
// ---------------------------------------------------------------------------

function cellValue(row: Position, col: ColumnDef): string {
  if (col.key === 'fee_total') {
    const missing = row.missing_fee_count
    if (row.fee_total === null) return `未提供（${missing} 笔）`
    const unit = row.currency === 'CNY' ? '元' : row.currency
    const known = `${row.fee_total} ${unit}`
    return missing ? `已知 ${known}（${missing} 笔未提供）` : known
  }
  const raw = (row as unknown as Record<string, unknown>)[col.key] as string | null | undefined
  switch (col.format) {
    case 'money':
      return fmtMoney(raw)
    case 'signedMoney':
      return fmtSignedMoney(raw) + gainArrow(raw)
    case 'pct':
      return fmtPct(raw) + gainArrow(raw)
    case 'shares':
      return fmtShares(raw)
    case 'days':
      return raw != null ? `${raw} 天` : '--'
    default:
      return raw ?? '--'
  }
}

function cellClass(row: Position, col: ColumnDef): string {
  const classes: string[] = [`pt__cell--${col.align}`]
  if (col.format === 'signedMoney' || col.format === 'pct') {
    const raw = (row as unknown as Record<string, unknown>)[col.key] as string | null | undefined
    const gc = gainClass(raw)
    if (gc) classes.push(gc)
  }
  return classes.join(' ')
}

// ---------------------------------------------------------------------------
// 排序箭头
// ---------------------------------------------------------------------------

function sortIcon(label: string): string {
  if (sortColumn.value !== label) return ''
  return sortDir.value === 'desc' ? ' ↓' : ' ↑'
}

// ---------------------------------------------------------------------------
// 合计行数值
// ---------------------------------------------------------------------------

const totalsGainClass = computed(() => {
  if (!totals.value) return ''
  return gainClass(totals.value.holding_gain)
})

const totalsGainPctClass = computed(() => {
  if (!totals.value) return ''
  return gainClass(totals.value.holding_gain_pct)
})

// ---------------------------------------------------------------------------
// 分页
// ---------------------------------------------------------------------------

const sections = computed(() => channelGroups.value.length
  ? channelGroups.value.map(group => ({
      group,
      rows: positions.value.filter(row => row.channel_id === group.channel_id),
    }))
  : [{ group: null, rows: positions.value }])

const totalPages = computed(() => Math.max(1, Math.ceil(totalCount.value / pageSize.value)))

// ---------------------------------------------------------------------------
// 行点击跳转资产详情
// ---------------------------------------------------------------------------

function goAsset(code: string): void {
  router.push({ name: 'asset-detail', params: { code } })
}
</script>

<template>
  <div class="pt">
    <!-- ================================================================ -->
    <!-- 工具栏                                                           -->
    <!-- ================================================================ -->
    <div class="pt__toolbar">
      <div class="pt__toolbar-left">
        <button
          class="pt__toggle"
          :class="{ 'pt__toggle--active': groupBy === 'asset' }"
          type="button"
          @click="setGroupBy('asset')"
        >
          按资产
        </button>
        <button
          class="pt__toggle"
          :class="{ 'pt__toggle--active': groupBy === 'channel' }"
          type="button"
          @click="setGroupBy('channel')"
        >
          按渠道
        </button>
      </div>
      <div class="pt__toolbar-right">
        <label class="pt__checkbox-label">
          <input
            type="checkbox"
            class="pt__checkbox"
            :checked="includeZero"
            @change="setIncludeZero(($event.target as HTMLInputElement).checked)"
          />
          显示已清仓
        </label>
        <button class="pt__btn" type="button" @click="colsOpen = !colsOpen">
          列设置
        </button>
      </div>
    </div>

    <!-- ================================================================ -->
    <!-- 错误提示                                                         -->
    <!-- ================================================================ -->
    <div v-if="error" class="pt__error" role="alert">{{ error }}</div>

    <!-- ================================================================ -->
    <!-- 空状态                                                           -->
    <!-- ================================================================ -->
    <EmptyState
      v-if="!loading && !error && positions.length === 0"
      title="暂无持仓数据"
      description="添加一笔交易后，这里会展示持仓明细。"
    />

    <!-- ================================================================ -->
    <!-- 表格                                                             -->
    <!-- ================================================================ -->
    <div v-if="positions.length > 0" ref="tableScroller" class="pt__table-wrap">
      <table class="pt__table">
        <thead class="pt__thead">
          <tr>
            <th
              v-for="col in visibleColumns"
              :key="col.key"
              class="pt__th"
              :class="{
                'pt__th--sortable': col.sortable,
                'pt__th--right': col.align === 'right',
              }"
              :aria-sort="
                col.sortable && sortColumn === col.label
                  ? sortDir === 'desc'
                    ? 'descending'
                    : 'ascending'
                  : undefined
              "
              @click="col.sortable && setSort(col.label)"
            >
              {{ col.label }}<span v-if="col.sortable" class="pt__sort-icon">{{ sortIcon(col.label) }}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          <template v-for="section in sections" :key="section.group?.channel_id ?? 'all'">
            <tr v-if="section.group" class="pt__channel">
              <th :colspan="visibleColumns.length" scope="rowgroup">
                {{ section.group.channel_name }}
              </th>
            </tr>
            <tr
              v-for="row in section.rows"
              :key="`${row.asset_code}-${row.channel_id ?? 'x'}-${row.venue}`"
              class="pt__row"
              :class="{ 'pt__row--closed': Number(row.shares) === 0 }"
              @click="goAsset(row.asset_code)"
            >
              <td
                v-for="col in visibleColumns"
                :key="col.key"
                :class="cellClass(row, col)"
              >
                <template v-if="col.format === 'capsule'">
                  <span class="pt__capsule" :class="`pt__capsule--${row.venue}`">
                    {{ venueLabel(row.venue) }}
                  </span>
                </template>
                <template v-else>
                  {{ cellValue(row, col) }}
                </template>
              </td>
            </tr>
            <tr v-if="section.group" class="pt__channel">
              <td :colspan="visibleColumns.length">
                市值小计 {{ fmtMoney(section.group.subtotal.market_value) }}
                · 持仓收益 {{ fmtSignedMoney(section.group.subtotal.holding_gain) }}
              </td>
            </tr>
          </template>
        </tbody>
        <tfoot class="pt__tfoot">
          <tr v-if="totals">
            <td
              v-for="col in visibleColumns"
              :key="col.key"
              class="pt__totals-cell"
              :class="[
                col.align === 'right' ? 'pt__cell--right' : 'pt__cell--left',
                col.key === 'holding_gain' ? totalsGainClass : '',
                col.key === 'holding_gain_pct' ? totalsGainPctClass : '',
              ]"
            >
              <template v-if="col.totals === false">
                <!-- 合计语义为空：保留单元格维持列对齐，不渲染内容 -->
              </template>
              <template v-else-if="col.key === 'asset_name'">
                持仓 {{ totals.count }} 只
                <span v-if="totals.missing_price > 0" class="pt__missing-badge">
                  缺价 {{ totals.missing_price }}
                </span>
                <span v-if="totals.missing_fx > 0" class="pt__missing-badge">
                  缺汇率 {{ totals.missing_fx }}
                </span>
              </template>
              <template v-else-if="col.key === 'market_value'">
                {{ fmtMoney(totals.market_value) }}
              </template>
              <template v-else-if="col.key === 'holding_gain'">
                {{ fmtSignedMoney(totals.holding_gain) }}{{ gainArrow(totals.holding_gain) }}
              </template>
              <template v-else-if="col.key === 'holding_gain_pct'">
                {{ fmtPct(totals.holding_gain_pct) }}{{ gainArrow(totals.holding_gain_pct) }}
              </template>
            </td>
          </tr>
        </tfoot>
      </table>
    </div>

    <!-- ================================================================ -->
    <!-- 分页                                                             -->
    <!-- ================================================================ -->
    <div v-if="totalPages > 1" class="pt__pagination">
      <button
        class="pt__page-btn"
        type="button"
        :disabled="currentPage <= 1"
        @click="setPage(currentPage - 1)"
      >
        ← 上一页
      </button>
      <span class="pt__page-info">
        {{ currentPage }} / {{ totalPages }}
      </span>
      <button
        class="pt__page-btn"
        type="button"
        :disabled="!hasMore"
        @click="setPage(currentPage + 1)"
      >
        下一页 →
      </button>
    </div>

    <!-- ================================================================ -->
    <!-- 加载遮罩（刷新时覆盖表格，但不替换为骨架屏）                      -->
    <!-- ================================================================ -->
    <div v-if="loading && positions.length > 0" class="pt__loading-overlay">
      <span class="pt__spinner" />
    </div>

    <!-- ================================================================ -->
    <!-- 列设置面板                                                       -->
    <!-- ================================================================ -->
    <ColumnSettings :open="colsOpen" @close="colsOpen = false" />
  </div>
</template>

<style scoped>
/* ------------------------------------------------------------------ */
/* 容器                                                               */
/* ------------------------------------------------------------------ */

.pt {
  position: relative;
}

/* ------------------------------------------------------------------ */
/* 工具栏                                                             */
/* ------------------------------------------------------------------ */

.pt__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
  gap: 12px;
  flex-wrap: wrap;
}

.pt__toolbar-left {
  display: flex;
  gap: 0;
}

.pt__toggle {
  padding: 7px 16px;
  border: 1px solid var(--border);
  background: var(--surface);
  font-size: 14px;
  color: var(--text-muted);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.pt__toggle:first-child {
  border-radius: 7px 0 0 7px;
}

.pt__toggle:last-child {
  border-radius: 0 7px 7px 0;
  border-left: none;
}

.pt__toggle--active {
  background: var(--accent);
  border-color: var(--accent);
  color: #fff;
  font-weight: 500;
}

.pt__toolbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.pt__checkbox-label {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
  color: var(--text-muted);
  cursor: pointer;
  user-select: none;
}

.pt__checkbox {
  width: 16px;
  height: 16px;
  accent-color: var(--accent);
  cursor: pointer;
}

.pt__btn {
  padding: 7px 16px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--surface);
  font-size: 14px;
  color: var(--text);
  cursor: pointer;
  transition: background 0.15s ease;
}

.pt__btn:hover:not(:disabled) {
  background: var(--surface-muted);
}

.pt__btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

/* ------------------------------------------------------------------ */
/* 错误提示                                                           */
/* ------------------------------------------------------------------ */

.pt__error {
  padding: 9px 12px;
  margin-bottom: 12px;
  border-radius: 8px;
  border: 1px solid var(--error-soft);
  background: var(--error-soft);
  font-size: 13px;
  color: var(--error);
}

/* ------------------------------------------------------------------ */
/* 表格容器                                                           */
/* ------------------------------------------------------------------ */

.pt__table-wrap {
  overflow-x: auto;
  border: 1px solid var(--border);
  border-radius: 12px;
  max-height: calc(100vh - 320px);
  overflow-y: auto;
}

.pt__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 15px;
}

/* ------------------------------------------------------------------ */
/* 表头                                                               */
/* ------------------------------------------------------------------ */

.pt__thead {
  position: sticky;
  top: 0;
  z-index: 2;
}

.pt__th {
  padding: 12px 16px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-muted);
  text-transform: none;
  text-align: left;
  white-space: nowrap;
  background: var(--surface-muted);
  border-bottom: 1px solid var(--border);
  user-select: none;
}

.pt__th--right {
  text-align: right;
}

.pt__th--sortable {
  cursor: pointer;
  transition: color 0.15s ease;
}

.pt__th--sortable:hover {
  color: var(--text);
}

.pt__sort-icon {
  display: inline-block;
  width: 14px;
  font-size: 10px;
}

/* ------------------------------------------------------------------ */
/* 行                                                                 */
/* ------------------------------------------------------------------ */

.pt__row {
  cursor: pointer;
  transition: background 0.12s ease;
  height: 46px;
}

.pt__row:hover {
  background: var(--surface-muted);
}

.pt__row:not(:last-child) td {
  border-bottom: 1px solid var(--border);
}

.pt__cell--left {
  text-align: left;
}

.pt__cell--right {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

td {
  padding: 12px 16px;
  color: var(--text);
  white-space: nowrap;
}

/* 资产名称列加粗 */
td:first-child {
  font-weight: 500;
  color: var(--text-strong);
}

/* ------------------------------------------------------------------ */
/* 涨跌色                                                             */
/* ------------------------------------------------------------------ */

.pt__gain--up {
  color: var(--up);
}

.pt__gain--down {
  color: var(--down);
}

/* ------------------------------------------------------------------ */
/* 场所胶囊                                                           */
/* ------------------------------------------------------------------ */

.pt__capsule {
  display: inline-block;
  padding: 2px 9px;
  border-radius: 4px;
  font-size: 13px;
  font-weight: 500;
  line-height: 1.6;
}

.pt__capsule--exchange {
  background: var(--accent-soft);
  color: var(--accent);
}

.pt__capsule--otc {
  background: var(--ok-soft);
  color: var(--ok);
}

/* ------------------------------------------------------------------ */
/* 合计行（sticky bottom）                                            */
/* ------------------------------------------------------------------ */

.pt__tfoot {
  position: sticky;
  bottom: 0;
  z-index: 2;
}

.pt__tfoot tr {
  background: var(--surface-muted);
  border-top: 2px solid var(--border-strong);
}

.pt__row--closed {
  opacity: 0.65;
}

.pt__channel th,
.pt__channel td {
  text-align: left;
  padding: 8px 12px;
}

.pt__totals-cell {
  padding: 13px 16px;
  font-size: 14px;
  font-weight: 600;
  color: var(--text-strong);
  white-space: nowrap;
}

.pt__totals-cell.pt__gain--up {
  color: var(--up);
}

.pt__totals-cell.pt__gain--down {
  color: var(--down);
}

.pt__missing-badge {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 5px;
  border-radius: 3px;
  font-size: 11px;
  font-weight: 500;
  background: var(--warning-soft);
  color: var(--warning);
}

/* ------------------------------------------------------------------ */
/* 分页                                                               */
/* ------------------------------------------------------------------ */

.pt__pagination {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 16px;
  margin-top: 14px;
}

.pt__page-btn {
  padding: 7px 16px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--surface);
  font-size: 14px;
  color: var(--text);
  cursor: pointer;
}

.pt__page-btn:hover:not(:disabled) {
  background: var(--surface-muted);
}

.pt__page-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.pt__page-info {
  font-size: 14px;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
}

/* ------------------------------------------------------------------ */
/* 加载遮罩                                                           */
/* ------------------------------------------------------------------ */

.pt__loading-overlay {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 12px;
  z-index: 10;
}

.pt__loading-overlay::before {
  content: '';
  position: absolute;
  inset: 0;
  background: var(--surface);
  opacity: 0.55;
  border-radius: 12px;
}

.pt__spinner {
  position: relative;
  z-index: 1;
  width: 22px;
  height: 22px;
  border: 2.5px solid var(--border);
  border-top-color: var(--accent);
  border-radius: 50%;
  animation: pt-spin 0.7s linear infinite;
}

@keyframes pt-spin {
  to { transform: rotate(360deg); }
}

/* ------------------------------------------------------------------ */
/* 响应式                                                             */
/* ------------------------------------------------------------------ */

@media (max-width: 640px) {
  .pt__toolbar {
    gap: 8px;
  }

  .pt__toolbar-right {
    flex-wrap: wrap;
    gap: 6px;
  }

  .pt__th,
  td {
    padding: 8px 10px;
    font-size: 13px;
  }

  .pt__th {
    font-size: 11px;
  }
}
</style>
