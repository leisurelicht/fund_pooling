<script setup lang="ts">
import { computed, ref, useTemplateRef } from 'vue'
import { useRouter } from 'vue-router'
import { assetDetailLocation } from '@/router/assetDetail'
import { usePositions } from '@/composables/usePositions'
import { useColumnSettings } from '@/composables/useColumnSettings'
import type { ColumnDef } from '@/composables/useColumnSettings'
import EmptyState from '@/components/shared/EmptyState.vue'
import ErrorBanner from '@/components/shared/ErrorBanner.vue'
import ColumnSettings from '@/components/overview/ColumnSettings.vue'
import type { Position, PositionEmptyReason } from '@/types/portfolio'
import PositionTotalsRow from './PositionTotalsRow.vue'
import { gainClass } from '@/utils/numberDisplay'
import { cellValue, missingReason } from './positionDisplay'

const router = useRouter()
const props = defineProps<{ summaryLoading?: boolean }>()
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
  emptyReason,
  hasMore,
  includeZero,
  groupBy,
  setSort,
  setPage,
  setIncludeZero,
  setGroupBy,
  retry,
  refresh,
} = usePositions(tableScroller, () => !props.summaryLoading)
defineExpose({ refresh })

const { visibleColumns: selectedColumns } = useColumnSettings()
const visibleColumns = computed(() => groupBy.value === 'channel'
  ? selectedColumns.value.filter(col => col.key !== 'channel_name')
  : selectedColumns.value)

/** 列设置面板开关。 */
const colsOpen = ref(false)
const showEmptyGuide = ref(true)
const emptyMessages: Record<PositionEmptyReason, string> = {
  no_transactions: '还没有交易记录，记第一笔吧。',
  no_active_channel: '先创建可用渠道，再录入初始持仓。',
  closed_hidden: '勾选「显示已清仓」可查看零份额持仓。',
  in_transit: '申购款仍在途，份额确认后会显示在这里。',
  no_settled_shares: '已有交易记录，当前没有已确认的持仓份额。',
}
const emptyGuide = computed(() => emptyReason.value && emptyMessages[emptyReason.value])
const showSkeleton = computed(() => loading.value && !totals.value)

const hasNameColumn = computed(() => visibleColumns.value.some(col => col.key === 'asset_name'))
const hasCodeColumn = computed(() => visibleColumns.value.some(col => col.key === 'asset_code'))

function priceLink(row: Position, col: ColumnDef): boolean {
  return row.latest_price === null
    && (col.key === 'latest_price' || (col.key === 'market_value' && row.market_value === null))
}

function cellClass(row: Position, col: ColumnDef) {
  return [
    `pt__cell--${col.align}`,
    col.format === 'signedMoney' || col.format === 'pct' ? gainClass(row[col.key]) : '',
  ]
}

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
  router.push(assetDetailLocation(code))
}
</script>

<template>
  <div class="pt" :aria-busy="loading">
    <!-- ================================================================ -->
    <!-- 工具栏                                                           -->
    <!-- ================================================================ -->
    <div class="pt__toolbar">
      <div class="pt__toolbar-left">
        <button
          class="pt__toggle"
          :class="{ 'pt__toggle--active': groupBy === 'asset' }"
          :disabled="loading"
          :aria-pressed="groupBy === 'asset'"
          type="button"
          @click="setGroupBy('asset')"
        >
          按资产
        </button>
        <button
          class="pt__toggle"
          :class="{ 'pt__toggle--active': groupBy === 'channel' }"
          :disabled="loading"
          :aria-pressed="groupBy === 'channel'"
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
            :disabled="loading"
            @click.prevent="setIncludeZero(!includeZero)"
          />
          显示已清仓
        </label>
        <button class="pt__btn" type="button" aria-haspopup="dialog" :aria-expanded="colsOpen" @click="colsOpen = !colsOpen">
          列设置
        </button>
      </div>
    </div>

    <!-- ================================================================ -->
    <!-- 错误提示                                                         -->
    <!-- ================================================================ -->
    <ErrorBanner :message="error" @dismiss="error = null">
      <button type="button" class="pt__inline-btn" @click="retry">重试</button>
    </ErrorBanner>

    <!-- ================================================================ -->
    <!-- 空状态                                                           -->
    <!-- ================================================================ -->
    <EmptyState
      v-if="totals && positions.length === 0"
      title="暂无持仓"
      :description="showEmptyGuide ? emptyGuide : undefined"
    >
      <button v-if="showEmptyGuide && emptyGuide" type="button" class="pt__inline-btn" @click="showEmptyGuide = false">关闭引导</button>
    </EmptyState>
    <EmptyState v-if="!loading && !totals && !error" title="持仓尚未加载">
      <button type="button" class="pt__inline-btn" @click="retry">重新加载</button>
    </EmptyState>

    <!-- ================================================================ -->
    <!-- 表格                                                             -->
    <!-- ================================================================ -->
    <EmptyState v-if="positions.length && !visibleColumns.length" title="请选择要显示的列" description="打开列设置后即可选择。" />
    <div v-if="(showSkeleton || positions.length) && visibleColumns.length" ref="tableScroller" class="pt__table-wrap">
      <table class="pt__table" aria-label="持仓明细">
        <thead class="pt__thead">
          <tr>
            <th
              v-for="col in visibleColumns"
              :key="col.key"
              class="pt__th"
              scope="col"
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
            >
              <button v-if="col.sortable" type="button" class="pt__sort" :disabled="loading" @click="setSort(col.label)">
                {{ col.label }}<span v-if="sortColumn === col.label" aria-hidden="true">{{ sortDir === 'desc' ? ' ↓' : ' ↑' }}</span>
              </button>
              <template v-else>{{ col.label }}</template>
            </th>
          </tr>
        </thead>
        <tbody v-if="showSkeleton" aria-label="正在加载持仓">
          <tr v-for="n in 3" :key="n" class="pt__skeleton-row" aria-hidden="true">
            <td v-for="col in visibleColumns" :key="col.key"><span /></td>
          </tr>
        </tbody>
        <tbody v-for="section in showSkeleton ? [] : sections" :key="section.group?.channel_id ?? 'all'">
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
            :tabindex="hasNameColumn ? undefined : 0"
            :aria-label="hasNameColumn ? undefined : `查看${row.asset_name}详情`"
            @keydown.enter.self="goAsset(row.asset_code)"
            @click="goAsset(row.asset_code)"
          >
            <td
              v-for="col in visibleColumns"
              :key="col.key"
              :class="cellClass(row, col)"
              :title="missingReason(row, col.key)"
              :tabindex="missingReason(row, col.key) && !priceLink(row, col) ? 0 : undefined"
            >
              <template v-if="col.key === 'asset_name'">
                <RouterLink :to="assetDetailLocation(row.asset_code)" class="pt__asset" @click.stop>
                  {{ row.asset_name }}
                </RouterLink>
                <span v-if="!hasCodeColumn" class="pt__detail">{{ row.asset_code }}</span>
              </template>
              <template v-else-if="col.format === 'capsule'">
                <span class="pt__capsule" :class="`pt__capsule--${row.venue}`">
                  {{ row.venue === 'exchange' ? '场内' : '场外' }}
                </span>
              </template>
              <RouterLink
                v-else-if="priceLink(row, col)"
                :to="assetDetailLocation(row.asset_code)"
                class="pt__price-link"
                :aria-label="`${row.asset_name}，${missingReason(row, col.key)}`"
                @click.stop
              >—</RouterLink>
              <template v-else>
                {{ cellValue(row, col) }}
                <time v-if="col.key === 'latest_price' && row.price_date" class="pt__detail" :datetime="row.price_date">
                  {{ row.price_date }}
                </time>
              </template>
            </td>
          </tr>
          <PositionTotalsRow v-if="section.group" :columns="visibleColumns" :totals="section.group.subtotal" label="渠道小计" />
        </tbody>
        <tfoot v-if="positions.length && totals" class="pt__tfoot">
          <PositionTotalsRow :columns="visibleColumns" :totals="totals" label="合计" />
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
        :disabled="loading || currentPage <= 1"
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
        :disabled="loading || !hasMore"
        @click="setPage(currentPage + 1)"
      >
        下一页 →
      </button>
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

.pt__inline-btn {
  padding: 2px 6px;
  border: none;
  background: transparent;
  color: inherit;
  text-decoration: underline;
  cursor: pointer;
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
  background: var(--surface);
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
  padding: 10px 12px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-muted);
  text-transform: none;
  text-align: left;
  white-space: nowrap;
  /* 与表体共用不透明底色，吸顶后遮住滚动行。 */
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  user-select: none;
}

.pt__th--right {
  text-align: right;
}

.pt__th.pt__th--sortable {
  padding: 0;
}

.pt__th--sortable:hover {
  color: var(--text);
}

.pt__sort {
  width: 100%;
  padding: 10px 12px;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: inherit;
  cursor: pointer;
}

.pt__sort:focus-visible,
.pt__asset:focus-visible,
.pt__price-link:focus-visible,
.pt__row:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

/* ------------------------------------------------------------------ */
/* 行                                                                 */
/* ------------------------------------------------------------------ */

.pt__row {
  cursor: pointer;
  transition: background 0.12s ease;
  height: 40px;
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
  padding: 3px 12px;
  line-height: 1.3;
  color: var(--text);
  white-space: nowrap;
}

.pt__detail {
  display: block;
  color: var(--text-muted);
  font-size: 11.5px;
  line-height: 1.2;
}

td[title]:focus-visible::after,
td[title]:has(:focus-visible)::after {
  display: block;
  content: attr(title);
  color: var(--text-muted);
  font-size: 11.5px;
}

.pt__asset {
  text-decoration: none;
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

.pt__price-link {
  color: inherit;
  text-decoration: none;
}

.pt__capsule {
  display: inline-block;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 12px;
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
  background: var(--surface-muted);
  border-top: 2px solid var(--border-strong);
}

.pt__row--closed {
  opacity: 0.65;
}

.pt__channel th {
  text-align: left;
  padding: 8px 12px;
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

.pt__skeleton-row {
  height: 40px;
}

.pt__skeleton-row span {
  display: block;
  width: 70%;
  min-width: 18px;
  height: 11px;
  border-radius: 4px;
  background: var(--border);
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
