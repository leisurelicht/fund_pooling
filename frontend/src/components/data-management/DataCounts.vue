<script setup lang="ts">
import type { LedgerCounts } from '@/types/dataManagement'

defineProps<{ counts: LedgerCounts }>()

const records = {
  sip_create_requests: '定投创建请求',
  redemption_receipts: '赎回回单', redemption_cancellations: '赎回结案记录',
  transaction_status_changes: '交易状态记录', sip_reconciliations: '定投核对记录',
  sip_slot_occupancies: '定投期次占用', sip_schedule_windows: '定投排期记录',
  sip_missing_rates: '定投缺汇率记录', snapshot_price_dependencies: '快照价格依赖',
  snapshot_fx_dependencies: '快照汇率依赖', snapshot_quote_uses: '历史行情引用',
  snapshot_rebuilds: '未完成的快照重算任务',
} as const
</script>

<template>
  <div class="counts">
    {{ counts.transactions }} 条交易（含转移）、{{ counts.sip_plans }} 个定投计划、
    {{ counts.channels }} 个渠道、{{ counts.snapshots }} 条快照（含期初基准）和 {{ counts.sync_states }} 条行情同步记录。
    <details>
      <summary>随账本删除的关联记录</summary>
      <ul>
        <li v-for="(label, key) in records" :key="key">{{ label }} {{ counts[key] }} 条</li>
      </ul>
    </details>
  </div>
</template>

<style scoped>
.counts { font-size: 14px; font-variant-numeric: tabular-nums; }
details { margin-top: 6px; color: var(--text-muted); font-size: 13px; }
summary { cursor: pointer; }
ul { display: grid; grid-template-columns: repeat(auto-fit, minmax(146px, 1fr)); gap: 4px; list-style: none; padding: 0; }
</style>
