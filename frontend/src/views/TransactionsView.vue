<script setup lang="ts">
import { ref, watch } from 'vue'
import { fetchTransactionReceipt } from '@/api/portfolio'
import ConfirmDialog from '@/components/transactions/ConfirmDialog.vue'
import VoidRestoreDialog from '@/components/transactions/VoidRestoreDialog.vue'
import ReceiptDialog from '@/components/transactions/ReceiptDialog.vue'
import { session } from '@/auth/session'
import type { User } from '@/api/auth'
import { ledgerReceipt, publishLedgerReceipt } from '@/composables/useRecordEntry'
import type { Transaction, TransactionReceipt } from '@/types/portfolio'
import { useRoute } from 'vue-router'
import EmptyState from '@/components/shared/EmptyState.vue'
import { missingValue, money, originalMoney, shareCount, unitPrice } from '@/components/shared/numberDisplay'
import { missingShares, rowActions, statusName, typeNames } from '@/components/transactions/transactionDisplay'
import { useTransactions } from '@/composables/useTransactions'

const route = useRoute()
const { params, result, loading, error, page, pageSize, ordering, pageNumbers, load, setParam, reset } = useTransactions()
const selected = ref<TransactionReceipt | null>(null)
const selectedAction = ref('')
watch(() => session.user, () => { selected.value = null })
const changeActions = ['撤销', '作废', '恢复为待确认']
const opening = ref(false)
const actionError = ref('')
function enabled(action: string) {
  return [...changeActions, '确认', '登记剩余结果', '查看回单', '操作历史'].includes(action)
}
let selectedOwner: User | null = null
async function openAction(id: number, action: string) {
  if (!enabled(action) || opening.value) return
  const owner = session.user
  selected.value = null
  ledgerReceipt.value = null
  opening.value = true
  actionError.value = ''
  try {
    const row = await fetchTransactionReceipt(id)
    if (!owner || owner !== session.user) return
    selectedOwner = owner
    if (changeActions.includes(action) && !rowActions(row).includes(action)) {
      actionError.value = '流水状态已更新，请重新核对'
      await load()
      return
    }
    selectedAction.value = action
    selected.value = row
  } catch (e) { if (owner === session.user) actionError.value = e instanceof Error ? e.message : '交易读取失败' }
  finally { opening.value = false }
}
function confirmed(row: Transaction) {
  selected.value = null
  publishLedgerReceipt(selectedOwner, row)
}
const types = ['buy', 'sell', 'cash_dividend', 'reinvest_dividend', 'share_adjustment', 'transfer', 'opening_balance', 'transfer_out', 'transfer_in'] as const
function inputValue(event: Event) {
  return (event.target as HTMLInputElement | HTMLSelectElement).value
}
function sort(field: 'trade_date' | 'amount') {
  void setParam('ordering', ordering.value === '-' + field ? field : '-' + field)
}
function sortState(field: string) {
  if (ordering.value === '-' + field) return 'descending'
  if (ordering.value === field) return 'ascending'
  return 'none'
}
</script>

<template>
  <div class="page transactions">
    <h2>交易记录</h2>
    <p v-if="actionError" role="alert">{{ actionError }}</p>
    <VoidRestoreDialog v-if="selected && changeActions.includes(selectedAction)" :row="selected" :restore="selectedAction === '恢复为待确认'" @close="selected = null" @saved="confirmed" />
    <ReceiptDialog v-else-if="selected && (['操作历史', '查看回单'].includes(selectedAction) || selected.status !== 'pending')" :history-only="selectedAction === '操作历史'" :row="selected" @close="selected = null" />
    <ConfirmDialog v-else-if="selected" :key="selected.version" :row="selected" @close="selected = null"
      @saved="confirmed" @reload="openAction(selected.id, '确认')" />
    <section v-if="route.query.form === 'transfer'" aria-label="持仓转移">
      <h3>持仓转移</h3>
      <p>转移表单将在交易转移功能上线后开放。</p>
    </section>
    <section v-if="false" aria-label="待确认交易"></section>
    <form class="filters" aria-label="流水筛选" @submit.prevent>
      <label>类型
        <select aria-label="类型" :value="params.type || ''" @change="setParam('type', inputValue($event))">
          <option value="">全部类型</option>
          <option v-for="kind in types" :key="kind" :value="kind">{{ kind === 'transfer' ? '转移' : typeNames[kind] }}</option>
        </select>
      </label>
      <label>来源
        <select aria-label="来源" :value="params.source || ''" @change="setParam('source', inputValue($event))">
          <option value="">全部来源</option><option value="sip">定投</option><option value="manual">手动</option>
        </select>
      </label>
      <label>开始日期<input type="date" :value="params.date_from || ''" :max="params.date_to" @change="setParam('date_from', inputValue($event))" /></label>
      <label>结束日期<input type="date" :value="params.date_to || ''" :min="params.date_from" @change="setParam('date_to', inputValue($event))" /></label>
      <details :open="Boolean(params.status || params.venue || params.asset_code || params.channel_id)">
        <summary>更多筛选</summary>
        <div class="more">
          <label>状态
            <select aria-label="状态" :value="params.status || ''" @change="setParam('status', inputValue($event))">
              <option value="">全部状态</option><option value="pending">待确认</option><option value="confirmed">已确认</option>
              <option value="voided">已作废</option><option value="failed">失败</option>
            </select>
          </label>
          <label>场所
            <select aria-label="场所" :value="params.venue || ''" @change="setParam('venue', inputValue($event))">
              <option value="">全部场所</option><option value="exchange">场内</option><option value="otc">场外</option>
            </select>
          </label>
          <label>资产代码<input :value="params.asset_code || ''" @change="setParam('asset_code', inputValue($event))" /></label>
          <label>渠道 ID<input type="number" min="1" :value="params.channel_id || ''" @change="setParam('channel_id', inputValue($event))" /></label>
        </div>
      </details>
      <button v-if="Object.keys(params).length" type="button" class="ghost-button" @click="reset">重置</button>
    </form>
    <section :aria-busy="loading" aria-label="交易流水">
      <p v-if="loading" role="status">加载中…</p>
      <p v-else-if="error" role="alert">{{ error }} <button type="button" class="ghost-button" @click="load">重试</button></p>
      <EmptyState v-else-if="!result?.count" title="暂无交易记录" :description="Object.keys(params).length ? '可调整筛选条件查看其他流水。' : '点击「记一笔」添加首笔交易。'" />
      <template v-else>
        <div class="table-wrap">
          <table>
            <thead><tr>
              <th :aria-sort="sortState('trade_date')"><button type="button" @click="sort('trade_date')">日期 {{ ordering === '-trade_date' ? '↓' : ordering === 'trade_date' ? '↑' : '↕' }}</button></th>
              <th>资产</th><th>类型</th><th>场所</th><th>渠道</th>
              <th class="number" :aria-sort="sortState('amount')"><button type="button" @click="sort('amount')">金额 {{ ordering === '-amount' ? '↓' : ordering === 'amount' ? '↑' : '↕' }}</button></th>
              <th class="number">份额</th><th class="number">价格</th><th class="number">手续费</th><th>状态</th><th>操作</th>
            </tr></thead>
            <tbody>
              <tr v-for="row in result.results" :key="row.id">
                <td>{{ row.trade_date }}<small v-if="row.failed_on">失败日 {{ row.failed_on }}</small><small v-else-if="row.confirm_date">确认日 {{ row.confirm_date }}</small></td>
                <td>{{ row.asset_name }}<small>{{ row.asset_code }} · {{ row.currency }}</small></td>
                <td>{{ typeNames[row.type] }} <span class="badge" :class="row.source">{{ row.source === 'sip' ? '定投' : '手动' }}</span></td>
                <td><span class="badge" :class="row.venue">{{ row.venue === 'exchange' ? '场内' : '场外' }}</span></td>
                <td>{{ row.channel_name }}</td>
                <td class="number">{{ row.amount == null ? missingValue : originalMoney(row.amount, row.currency) }}
                  <small v-if="row.confirmed_amount != null">确认 {{ originalMoney(row.confirmed_amount, row.currency) }}</small>
                  <small v-if="row.refund_amount != null">应退 {{ originalMoney(row.refund_amount, row.currency) }}</small>
                  <small v-if="row.net_proceeds != null">净款 {{ originalMoney(row.net_proceeds, row.currency) }}</small>
                  <small v-if="row.realized_gain != null">历史已实现 {{ money(row.realized_gain) }}</small>
                </td>
                <td class="number">{{ row.shares == null ? missingShares(row) : shareCount(row.shares) }}
                  <template v-if="row.confirmed_shares != null">
                    <small>成交 {{ shareCount(row.confirmed_shares) }}</small>
                    <small v-if="row.status === 'pending' && row.remaining_shares != null">待办理 {{ shareCount(row.remaining_shares) }}</small>
                    <small v-if="row.cancelled_shares != null && Number(row.cancelled_shares) > 0">已取消 {{ shareCount(row.cancelled_shares) }}</small>
                  </template>
                </td>
                <td class="number">{{ row.nav == null ? missingValue : unitPrice(row.nav, row.currency) }}</td><td class="number">{{ row.fee == null ? '未提供' : originalMoney(row.fee, row.currency) }}</td>
                <td><span class="badge" :class="row.status">{{ statusName(row) }}</span></td>
                <td><div class="actions">
                  <button v-for="action in rowActions(row)" :key="action" type="button" :disabled="!enabled(action) || opening" :title="enabled(action) ? undefined : action + '功能尚未开放'" @click="openAction(row.id, action)">{{ action }}</button>
                  <span v-if="!rowActions(row).length">—</span>
                </div></td>
              </tr>
            </tbody>
          </table>
        </div>
        <nav aria-label="交易流水分页">
          <span>共 {{ result.count }} 条</span>
          <button type="button" aria-label="上一页" :disabled="!result.previous" @click="setParam('page', String(page - 1))">‹</button>
          <template v-for="(n, i) in pageNumbers" :key="n">
            <span v-if="i && n - pageNumbers[i - 1]! > 1">…</span>
            <button type="button" :aria-current="n === page ? 'page' : undefined" @click="setParam('page', String(n))">{{ n }}</button>
          </template>
          <button type="button" aria-label="下一页" :disabled="!result.next" @click="setParam('page', String(page + 1))">›</button>
          <span>每页 {{ pageSize }} 条</span>
        </nav>
      </template>
    </section>
  </div>
</template>

<style scoped>
.transactions { color: var(--text); }
h2 { margin: 0 0 16px; font-size: 24px; color: var(--text-strong); }
.filters, .more, nav { display: flex; flex-wrap: wrap; align-items: end; gap: 10px 14px; }
.filters { margin-bottom: 16px; }
.filters label { display: grid; gap: 4px; color: var(--text-muted); font-size: 12px; }
.filters input, .filters select, nav button { padding: 6px 9px; background: var(--surface); color: var(--text); border: 1px solid var(--border); border-radius: 6px; font: inherit; }
input { max-width: 10rem; }
summary { font-size: 13px; cursor: pointer; }
.more { margin-top: 8px; }
.table-wrap { max-height: max(240px, calc(100vh - 285px)); overflow: auto; border: 1px solid var(--border); border-radius: 10px; background: var(--surface); }
table { width: 100%; border-collapse: separate; border-spacing: 0; font-size: 13px; white-space: nowrap; font-variant-numeric: tabular-nums; }
th, td { padding: 10px; text-align: left; border-bottom: 1px solid var(--border); }
th { position: sticky; top: 0; z-index: 1; background: var(--surface); color: var(--text-muted); font-size: 12px; }
th button { background: transparent; color: inherit; border: 0; padding: 0; font: inherit; cursor: pointer; }
tbody tr:last-child td { border: 0; }
td small { display: block; margin-top: 3px; color: var(--text-muted); }
.number { text-align: right; }
.badge { display: inline-block; padding: 2px 7px; border-radius: 20px; font-size: 12px; }
.badge.pending { color: var(--warning); background: var(--warning-soft); }
.badge.confirmed, .badge.exchange, .badge.sip { color: var(--accent); background: var(--accent-soft); }
.badge.otc { color: var(--ok); background: var(--ok-soft); }
.badge.voided, .badge.manual { color: var(--text-muted); background: var(--surface-muted); }
.badge.failed { color: var(--error); background: var(--error-soft); }
.actions { display: flex; gap: 5px; }
.actions button { border: 0; padding: 0; background: transparent; color: var(--text-muted); font: inherit; cursor: not-allowed; }
.actions button:not(:disabled) { color: var(--accent); cursor: pointer; }
nav { margin-top: 14px; align-items: center; justify-content: end; gap: 6px; color: var(--text-muted); font-size: 13px; }
nav span:first-child { margin-right: auto; }
nav button:not(:disabled) { cursor: pointer; }
nav button[aria-current] { background: var(--accent-soft); color: var(--accent); border-color: var(--accent); }
nav button:disabled { opacity: 0.45; }
</style>
