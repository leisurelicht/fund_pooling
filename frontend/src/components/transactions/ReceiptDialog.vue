<script setup lang="ts">
import type { TransactionReceipt } from '@/types/portfolio'
import { originalMoney, shareCount } from '@/components/shared/numberDisplay'
import { statusName } from './transactionDisplay'
const { row } = defineProps<{ row: TransactionReceipt; historyOnly?: boolean }>()
const emit = defineEmits<{ close: [] }>()
const statuses = { pending: '待确认', confirmed: '已确认', failed: '失败', voided: '已作废' }
const timestamp = (value: string) => new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
const amount = (value: string | null | undefined) => value == null ? '未提供' : originalMoney(value, row.currency)
</script>

<template>
  <Teleport to="body">
    <div class="backdrop" @click.self="emit('close')" @keydown.esc="emit('close')">
      <section role="dialog" aria-modal="true" aria-labelledby="receipt-title">
        <h2 id="receipt-title">{{ historyOnly ? '操作历史' : '交易回单' }}</h2>
        <p>{{ row.asset_name }} · {{ row.channel_name }} · {{ statusName(row) }}</p>
        <p>{{ row.type === 'buy' ? '扣款日' : '申请日' }} {{ row.trade_date }}
          <span v-if="row.effective_application_date"> · 有效申请日 {{ row.effective_application_date }}</span></p>
        <p v-if="row.failed_on">平台失败日 {{ row.failed_on }}</p>
        <p v-if="row.confirm_date">实际确认日 {{ row.confirm_date }}</p>
        <template v-if="row.type === 'buy'">
          <p>实扣 {{ amount(row.amount) }} · 确认 {{ amount(row.confirmed_amount) }} · 应退 {{ amount(row.refund_amount) }}</p>
          <p v-if="row.shares && row.confirmed_amount != null">成交 {{ shareCount(row.shares) }} 份 · 净值 {{ row.nav }} · 申购费 {{ amount(row.fee) }}</p>
        </template>
        <template v-else>
          <p>申请 {{ shareCount(row.shares!) }} 份 · 成交 {{ shareCount(row.confirmed_shares!) }} 份 · 待办理 {{ shareCount(row.remaining_shares!) }} 份</p>
          <p>毛额 {{ amount(row.amount) }} · 费用 {{ amount(row.fee) }} · 净款 {{ amount(row.net_proceeds) }}</p>
          <article v-for="fill in row.receipts" :key="fill.id">
            <strong>{{ fill.confirm_date }} · 成交 {{ shareCount(fill.shares) }} 份</strong>
            <p>净值 {{ fill.nav }} · 成交汇率 {{ fill.fx_rate }}</p>
            <p>毛额 {{ amount(fill.amount) }} · 费用 {{ amount(fill.fee) }} · 净款 {{ amount(fill.net_proceeds) }}</p>
            <p>{{ { cancel: '余量取消', defer: '余量延期', complete: '全部成交' }[fill.remainder] }}</p>
          </article>
          <article v-if="row.remainder_cancellation"><strong>{{ row.remainder_cancellation.cancelled_on }} · 平台取消余量</strong>
            <p>释放 {{ shareCount(row.remainder_cancellation.released_shares) }} 份</p></article>
        </template>
        <article v-if="historyOnly || row.status_changes.length || row.reconciliations.length">
          <h3 v-if="!historyOnly">操作历史</h3>
          <p v-for="change in row.status_changes" :key="change.id">{{ timestamp(change.occurred_at) }} · {{ statuses[change.previous_status] }} → {{ statuses[change.new_status] }}</p>
          <p v-for="event in row.reconciliations" :key="event.occurred_at">{{ timestamp(event.occurred_at) }} · {{ event.decision }}（原笔 #{{ event.original_id }}，补位 #{{ event.replacement_id }}）</p>
          <p v-if="!row.status_changes.length && !row.reconciliations.length">暂无作废、恢复或核对记录</p>
        </article>
        <button type="button" autofocus @click="emit('close')">关闭</button>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.backdrop { position: fixed; inset: 0; padding: 12px; display: grid; place-items: center; z-index: 202; background: #0006; }
section { width: min(480px, 100%); max-height: 90dvh; overflow: auto; padding: 20px; color: var(--text); background: var(--surface); border-radius: 12px; }
article { padding: 8px 0; border-top: 1px solid var(--border); }
h2, p { margin: 0 0 8px; }
button { padding: 6px 12px; background: var(--surface); color: var(--text); border: 1px solid var(--border); border-radius: 6px; cursor: pointer; }
</style>
