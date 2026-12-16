<script setup lang="ts">
import type { Currency } from '@/types/marketData'
import type { SIPPlanInput } from '@/types/portfolio'
import { frequencyLabel, planMoney } from './planDisplay'

defineProps<{ terms: SIPPlanInput; assetName: string; channelName: string; currency: Currency }>()
</script>

<template>
  <dl>
    <dt>资产</dt><dd>{{ terms.asset_code }} {{ assetName }}</dd>
    <dt>渠道</dt><dd>{{ channelName }}</dd>
    <dt>每期金额</dt><dd>{{ planMoney(terms.amount, currency) }}</dd>
    <dt>周期</dt><dd>{{ frequencyLabel(terms) }}</dd>
    <template v-if="terms.frequency !== 'daily'">
      <dt>遇非交易日</dt><dd>{{ terms.on_non_trading === 'postpone' ? '顺延' : '跳过' }}</dd>
    </template>
    <dt>起始日</dt><dd>{{ terms.start_date }}</dd>
    <dt>结束条件</dt>
    <dd>{{ terms.end_type === 'by_count' ? `${terms.end_count} 期` : terms.end_type === 'by_date' ? `截至 ${terms.end_date}（含当天）` : '不限' }}</dd>
  </dl>
</template>

<style scoped>
dl { display: grid; grid-template-columns: auto 1fr; gap: 6px 16px; font-size: 14px; }
dt { color: var(--text-muted); }
dd { margin: 0; overflow-wrap: anywhere; }
</style>
