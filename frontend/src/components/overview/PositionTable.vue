<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { assetDetailLocation } from '@/router/assetDetail'
import type { ColumnDef } from '@/composables/useColumnSettings'
import type { Position, PositionTotals } from '@/types/portfolio'
import PositionTotalsRow from './PositionTotalsRow.vue'
import { gainClass } from '@/utils/numberDisplay'
import { cellValue, missingReason, type PositionSection } from './positionDisplay'

const router = useRouter()
const props = defineProps<{
  sections: PositionSection[]
  totals: PositionTotals | null
  visibleColumns: ColumnDef[]
  sortColumn: string
  sortDir: 'asc' | 'desc'
  loading: boolean
  showSkeleton: boolean
}>()
const emit = defineEmits<{ sort: [label: string] }>()

const hasNameColumn = computed(() => props.visibleColumns.some(col => col.key === 'asset_name'))
const hasCodeColumn = computed(() => props.visibleColumns.some(col => col.key === 'asset_code'))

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

function goAsset(code: string): void {
  router.push(assetDetailLocation(code))
}
</script>

<template>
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
          <button v-if="col.sortable" type="button" class="pt__sort" :disabled="loading" @click="emit('sort', col.label)">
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
    <tfoot v-if="totals" class="pt__tfoot">
      <PositionTotalsRow :columns="visibleColumns" :totals="totals" label="合计" />
    </tfoot>
  </table>
</template>

<style scoped>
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

</style>
