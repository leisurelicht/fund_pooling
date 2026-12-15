<script setup lang="ts">
import { computed } from 'vue'
import type { Position } from '@/types/portfolio'
import { gainClass, gainText, missingValue, money } from '@/utils/numberDisplay'

const props = defineProps<{
  position: Pick<Position, 'market_value' | 'holding_gain_pct'>
  showValue: boolean
  showRate: boolean
}>()

// 极小持仓成本可能产生超长百分比。保留末尾数字与百分号、箭头在同一行。
const rateParts = computed(() => {
  const text = gainText(props.position.holding_gain_pct, 'pct')
  const split = text.search(/\d{3}\.\d+% [↑↓]$/)
  return split > 1 ? [text.slice(0, split), text.slice(split)] : [text]
})
</script>

<template>
  <span v-if="showValue || showRate" class="pc__figures">
    <span v-if="showValue" class="pc__caption">市值</span>
    <span v-if="showValue" class="pc__value">
      <template v-if="position.market_value === null">{{ missingValue }}</template>
      <template v-else>
        <span v-for="(part, i) in money(position.market_value).match(/[^,]+,?/g)" :key="i" class="pc__part">{{ part }}</span>
      </template>
    </span>
    <span v-if="showRate" class="pc__caption">持仓收益率</span>
    <span v-if="showRate" class="pc__pct" :class="gainClass(position.holding_gain_pct)">
      <span v-for="(part, i) in rateParts" :key="i" class="pc__part">{{ part }}</span>
    </span>
  </span>
</template>

<style scoped>
.pc__figures {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.pc__caption {
  position: absolute;
  clip-path: inset(50%);
  width: 1px;
  height: 1px;
  overflow: hidden;
}
.pc__value { display: block; font-size: 14px; }
.pc__part { display: inline-block; }
.pc__pct { display: block; font-size: 12px; }
.pc__pct .pc__part:last-child { white-space: nowrap; }
.pt__gain--up { color: var(--up); }
.pt__gain--down { color: var(--down); }
</style>
