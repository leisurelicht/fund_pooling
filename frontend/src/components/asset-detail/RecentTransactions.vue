<script setup lang="ts">
import { missingShares, statusName, typeNames } from '@/components/transactions/transactionDisplay'
import type { RecentTransaction } from '@/types/portfolio'
import { missingValue, originalMoney, shareCount, unitPrice } from '@/utils/numberDisplay'

defineProps<{ code: string; transactions: RecentTransaction[] }>()
</script>

<template>
  <section class="recent" aria-labelledby="asset-transactions">
    <h2 id="asset-transactions">最近交易</h2>
    <p v-if="!transactions.length" class="empty">暂无交易记录</p>
    <table v-else aria-labelledby="asset-transactions">
      <thead>
        <tr>
          <th>日期</th><th>类型</th><th>渠道</th>
          <th class="number">金额</th><th class="number">份额</th><th class="number">价格</th><th>状态</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in transactions.slice(0, 10)" :key="row.id">
          <td><time :datetime="row.trade_date">{{ row.trade_date }}</time></td>
          <td><span class="kind">{{ row.source === 'sip' ? '定投' : '' }}{{ typeNames[row.type] }}</span></td>
          <td class="channel">{{ row.channel_name }}</td>
          <td class="number" data-label="金额">
            {{ row.amount == null ? missingValue : originalMoney(row.amount, row.currency) }}
            <small v-if="row.confirmed_amount != null">确认 {{ originalMoney(row.confirmed_amount, row.currency) }}</small>
            <small v-if="row.refund_amount != null && Number(row.refund_amount) > 0">应退 {{ originalMoney(row.refund_amount, row.currency) }}</small>
            <small v-if="row.net_proceeds != null">净款 {{ originalMoney(row.net_proceeds, row.currency) }}</small>
            <small v-if="row.fee != null">手续费 {{ originalMoney(row.fee, row.currency) }}</small>
          </td>
          <td class="number" data-label="份额">
            {{ row.shares == null ? missingShares(row) : shareCount(row.shares) }}
            <small v-if="row.confirmed_shares != null">成交 {{ shareCount(row.confirmed_shares) }}</small>
            <small v-if="row.status === 'pending' && row.remaining_shares != null">待办理 {{ shareCount(row.remaining_shares) }}</small>
            <small v-if="row.cancelled_shares != null && Number(row.cancelled_shares) > 0">已取消 {{ shareCount(row.cancelled_shares) }}</small>
          </td>
          <td class="number" data-label="价格">{{ row.nav == null ? missingValue : unitPrice(row.nav, row.currency) }}</td>
          <td class="status" :class="row.status">{{ statusName(row) }}</td>
        </tr>
      </tbody>
    </table>
    <RouterLink :to="{ name: 'transactions', query: { asset: code } }">查看全部 →</RouterLink>
  </section>
</template>

<style scoped>
/* At the end of the page, leave the entire link above the floating entry button. */
.recent { min-width: 0; margin-bottom: 40px; font-size: 14px; font-variant-numeric: tabular-nums; }
h2 { margin: 0 0 12px; color: var(--text-strong); font-size: 18px; }
.empty { text-align: center; color: var(--text-muted); margin: 0; padding: 20px 0; }
table { width: 100%; border-spacing: 0; font-size: 13px; }
th, td { text-align: left; padding: 8px; border-bottom: 1px solid var(--border); }
th { background: var(--surface-muted); color: var(--text-muted); font-weight: 500; }
time, .kind { white-space: nowrap; }
.kind { display: inline-block; border-radius: 99px; padding: 2px 8px; font-size: 12px; color: var(--accent); background: var(--accent-soft); }
.number { text-align: right; }
td.number, .channel { color: var(--text-strong); overflow-wrap: anywhere; }
small { display: block; margin-top: 3px; color: var(--text-muted); font-size: 12px; }
.pending { color: var(--warning); }
.failed { color: var(--error); }
.voided { color: var(--text-muted); }
a { display: block; width: fit-content; margin: 4px 0 0 auto; padding: 8px 0; color: var(--accent); }
@media (max-width: 800px) {
  thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(100%); }
  table, tbody { display: block; }
  tr { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px 8px; padding: 10px 0; border-bottom: 1px solid var(--border); }
  td { padding: 0; border: 0; }
  .channel { grid-column: 1 / -1; }
  .status { grid-column: 3; grid-row: 1; text-align: right; }
  .number { text-align: left; }
  .number::before { content: attr(data-label); display: block; color: var(--text-muted); font-size: 12px; }
}
@media (max-width: 640px) {
  .recent { margin-bottom: calc(80px + env(safe-area-inset-bottom, 0px)); }
}
@media (max-width: 440px) {
  tr { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .channel { grid-column: 1; }
  .status { grid-column: 2; grid-row: 2; }
  td:nth-child(2), .number { text-align: right; }
  .number { grid-column: 1 / -1; }
  .number::before { float: left; }
}
</style>
