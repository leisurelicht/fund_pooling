<script setup lang="ts">
import { computed } from 'vue'
import type { ColumnDef } from '@/composables/useColumnSettings'
import type { PositionTotals } from '@/types/portfolio'
import { gainClass, gainText, money } from '@/utils/numberDisplay'

const props = defineProps<{ columns: ColumnDef[]; totals: PositionTotals; label: string }>()
const hasNameColumn = computed(() => props.columns.some(col => col.key === 'asset_name'))
const omissionLabels = computed(() => [
  props.totals.missing_price && `${props.totals.missing_price} 行缺价未计入`,
  props.totals.missing_fx && `${props.totals.missing_fx} 行缺汇率未计入`,
].filter(Boolean))
const missingPctReason = computed(() => props.totals.holding_gain_pct === null
  ? '可估值持仓的剩余成本为零，无法计算持仓收益率'
  : undefined)
const separatePct = computed(() => props.columns.some(col => col.key === 'holding_gain_pct'))
</script>

<template>
  <tr v-if="!hasNameColumn" class="pt__totals">
    <th :colspan="columns.length" scope="row">
      {{ label }} {{ totals.count }} 只
      <span v-for="note in omissionLabels" :key="note" class="pt__omission">{{ note }}</span>
    </th>
  </tr>
  <tr class="pt__totals">
    <td v-for="col in columns" :key="col.key" :class="{ 'pt__numeric': col.align === 'right' }">
      <template v-if="col.totals === false" />
      <div v-else-if="col.key === 'asset_name'">
        {{ label }} {{ totals.count }} 只
        <span v-for="note in omissionLabels" :key="note" class="pt__omission">{{ note }}</span>
      </div>
      <template v-else-if="col.key === 'market_value'">{{ money(totals.market_value) }}</template>
      <template v-else-if="col.key === 'remaining_cost'">{{ money(totals.remaining_cost) }}</template>
      <template v-else-if="col.key === 'realized_gain'">
        <span :class="gainClass(totals.realized_gain)">{{ gainText(totals.realized_gain, 'signedMoney') }}</span>
      </template>
      <template v-else-if="col.key === 'holding_gain'">
        <span :class="gainClass(totals.holding_gain)">{{ gainText(totals.holding_gain, 'signedMoney') }}</span>
        <small v-if="!separatePct" :title="missingPctReason" :class="gainClass(totals.holding_gain_pct)">
          收益率 {{ gainText(totals.holding_gain_pct, 'pct') }}
        </small>
      </template>
      <span v-else-if="col.key === 'holding_gain_pct'" :title="missingPctReason" :class="gainClass(totals.holding_gain_pct)">
        {{ gainText(totals.holding_gain_pct, 'pct') }}
      </span>
    </td>
  </tr>
</template>

<style scoped>
.pt__totals {
  background: var(--surface-muted);
  color: var(--text-strong);
  font-size: 14px;
  font-weight: 600;
}

th, td {
  padding: 8px 12px;
  white-space: nowrap;
}

th { text-align: left; }

.pt__numeric {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.pt__omission,
small {
  display: block;
  font-weight: 500;
  font-size: 11.5px;
}

.pt__omission {
  color: var(--warning);
}

.pt__gain--up { color: var(--up); }
.pt__gain--down { color: var(--down); }
</style>
