<script setup lang="ts">
import { computed, ref, useTemplateRef, watch } from 'vue'
import { ApiError } from '@/api/client'
import { fetchTransaction } from '@/api/portfolio'
import EditDialog from '@/components/transactions/EditDialog.vue'
import ConfirmDialog from '@/components/transactions/ConfirmDialog.vue'
import VoidRestoreDialog from '@/components/transactions/VoidRestoreDialog.vue'
import ReceiptDialog from '@/components/transactions/ReceiptDialog.vue'
import TransactionActions from '@/components/transactions/TransactionActions.vue'
import { session } from '@/auth/session'
import type { User } from '@/api/auth'
import { ledgerReceipt, publishLedgerReceipt } from '@/stores/ledger'
import type { LedgerReceipt, TransactionReceipt } from '@/types/portfolio'
import { useRoute, useRouter } from 'vue-router'
import TransferForm from '@/components/transactions/TransferForm.vue'
import AssetFilter from '@/components/transactions/AssetFilter.vue'
import ChannelDropdown from '@/components/shared/ChannelDropdown.vue'
import EmptyState from '@/components/shared/EmptyState.vue'
import { missingValue, money, originalMoney, shareCount, unitPrice } from '@/utils/numberDisplay'
import { missingShares, rowActions, statusName, typeNames } from '@/components/transactions/transactionDisplay'
import { usePendingTransactions, useTransactions } from '@/composables/useTransactions'
import { useListReturn } from '@/composables/useListReturn'
import { assetDetailLocation } from '@/router/assetDetail'

const route = useRoute()
const router = useRouter()
function closeTransfer() {
  const query = { ...route.query }
  delete query.form
  void router.replace({ query, hash: route.hash })
}
const { params, result, loading, error, page, pageSize, ordering, pageNumbers, load, setParam, reset } = useTransactions()
const table = useTemplateRef<HTMLElement>('table')
const pendingTable = useTemplateRef<HTMLElement>('pendingTable')
const { saved, restoreWhenReady } = useListReturn('transactions', table, () => ({
  pendingPage: pendingPage.value, filtersOpen: filtersOpen.value,
}), pendingTable)
const showMore = computed(() => Boolean(params.value.status || params.value.venue || params.value.asset_code || params.value.channel_id))
const filtersOpen = ref(typeof saved?.filtersOpen === 'boolean' ? saved.filtersOpen : showMore.value)
watch(showMore, open => { filtersOpen.value = open })
function clearInvalidChannel() {
  const query = { ...route.query }
  delete query.channel_id
  delete query.page
  return router.replace({ query, hash: route.hash })
}

const initialPending = typeof saved?.pendingPage === 'number' && Number.isSafeInteger(saved.pendingPage)
  && saved.pendingPage > 0 ? saved.pendingPage : 1
const {
  result: pending, page: pendingPage, remaining: remainingPending, loading: pendingLoading,
  error: pendingError, load: loadPending,
} = usePendingTransactions(initialPending)
restoreWhenReady(
  () => loading.value ? undefined : !!result.value?.count && saved?.fullPath === route.fullPath,
  () => pendingLoading.value ? undefined : !!pending.value?.count && pendingPage.value === initialPending,
)
const selected = ref<TransactionReceipt | null>(null)
const selectedAction = ref('')
watch(() => session.user, () => { selected.value = null })
const changeActions = ['撤销', '作废', '恢复为待确认']
const editActions = ['修改', '改实扣金额', '删除']
const opening = ref(false)
const actionError = ref('')
let selectedOwner: User | null = null
async function missingTransaction() {
  selected.value = null
  actionError.value = '该流水已删除或已无法访问。'
  await Promise.all([load(), loadPending()])
}
async function openAction(id: number, action: string) {
  if (opening.value) return
  const owner = session.user
  selected.value = null
  ledgerReceipt.value = null
  opening.value = true
  actionError.value = ''
  try {
    const row = await fetchTransaction(id)
    if (!owner || owner !== session.user) return
    selectedOwner = owner
    if ((changeActions.includes(action) || editActions.includes(action)) && !rowActions(row).includes(action)) {
      actionError.value = '流水状态已更新，请重新核对'
      await Promise.all([load(), loadPending()])
      return
    }
    selectedAction.value = action
    selected.value = row
  } catch (e) {
    if (owner !== session.user) return
    if (e instanceof ApiError && e.status === 404) await missingTransaction()
    else actionError.value = e instanceof Error ? e.message : '交易读取失败'
  }
  finally { opening.value = false }
}
async function reloadSelected() {
  const row = selected.value
  if (row) await Promise.all([openAction(row.id, selectedAction.value), load(), loadPending()])
}
function confirmed(row: LedgerReceipt) {
  selected.value = null
  publishLedgerReceipt(selectedOwner, row)
}
const types = ['buy', 'sell', 'cash_dividend', 'reinvest_dividend', 'share_adjustment', 'transfer', 'opening_balance', 'transfer_out', 'transfer_in'] as const
function inputValue(event: Event) {
  return (event.target as HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement).value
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
    <VoidRestoreDialog v-if="selected && changeActions.includes(selectedAction)" :row="selected" :restore="selectedAction === '恢复为待确认'" @close="selected = null" @saved="confirmed" @missing="missingTransaction" />
    <EditDialog v-else-if="selected && editActions.includes(selectedAction)" :row="selected" :deleting="selectedAction === '删除'"
      @close="selected = null" @saved="confirmed" @missing="missingTransaction" @reload="reloadSelected" />
    <ReceiptDialog v-else-if="selected && (['操作历史', '查看回单'].includes(selectedAction) || selected.status !== 'pending')" :history-only="selectedAction === '操作历史'" :row="selected" @close="selected = null" />
    <ConfirmDialog v-else-if="selected" :key="selected.version" :row="selected" @close="selected = null"
      @saved="confirmed" @missing="missingTransaction" @reload="openAction(selected.id, '确认')" />
    <TransferForm v-if="route.query.form === 'transfer'" @close="closeTransfer" />
    <section v-if="pending?.count || pendingError" class="pending-panel" aria-label="待确认交易" :aria-busy="pendingLoading">
      <h3>待确认<span v-if="pending">（{{ pending.count }}）</span></h3>
      <p v-if="pendingError" role="alert">待确认交易加载失败：{{ pendingError }}
        <button type="button" class="ghost-button" @click="loadPending()">重试</button>
      </p>
      <template v-else-if="pending">
        <div ref="pendingTable" class="pending-table">
          <table>
            <thead><tr><th>日期</th><th>资产</th><th>类型</th><th>场所</th><th class="number">金额</th><th class="number">份额</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="row in pending.results" :key="row.id">
                <td><RouterLink :to="{ name: 'transaction-detail', params: { id: row.id }, query: route.query }">{{ row.trade_date }}</RouterLink><small v-if="row.expected_confirm_date">预计确认 {{ row.expected_confirm_date }}</small></td>
                <td><RouterLink :to="assetDetailLocation(row.asset_code)">{{ row.asset_name }}</RouterLink><small>{{ row.asset_code }} · {{ row.channel_name }}</small></td>
                <td><span class="badge" :class="row.source">{{ row.source === 'sip' ? '定投' : '手动' }}{{ typeNames[row.type] }}</span></td>
                <td><span class="badge" :class="row.venue">{{ row.venue === 'exchange' ? '场内' : '场外' }}</span></td>
                <td class="number">{{ row.amount == null ? missingValue : originalMoney(row.amount, row.currency) }}</td>
                <td class="number">
                  <template v-if="row.remaining_shares != null && Number(row.confirmed_shares) > 0">赎回处理中 · 剩余 {{ shareCount(row.remaining_shares) }} 份</template>
                  <template v-else>{{ row.shares == null ? '份额待定' : shareCount(row.shares) + ' 份' }}</template>
                </td>
                <td><TransactionActions :row="row" :busy="opening || pendingLoading" @action="openAction" /></td>
              </tr>
            </tbody>
          </table>
        </div>
        <nav v-if="pending.previous || pending.next" aria-label="待确认交易分页">
          <button v-if="pending.previous" type="button" :disabled="pendingLoading" @click="loadPending(pendingPage - 1)">上一页</button>
          <button v-if="pending.next" type="button" :disabled="pendingLoading" @click="loadPending(pendingPage + 1)">还有 {{ remainingPending }} 条待确认</button>
        </nav>
      </template>
    </section>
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
      <div class="filter-actions">
        <button class="filter-toggle" type="button" :aria-expanded="filtersOpen"
                aria-controls="transaction-more-filters" @click="filtersOpen = !filtersOpen">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
               stroke-width="1.8" stroke-linecap="round" aria-hidden="true">
            <path d="M3 7h3m6 0h9M3 17h9m6 0h3" />
            <circle cx="9" cy="7" r="3" /><circle cx="15" cy="17" r="3" />
          </svg>
          更多筛选
        </button>
        <button v-if="Object.keys(params).length" type="button" class="ghost-button" @click="reset">重置</button>
      </div>
      <div v-show="filtersOpen" id="transaction-more-filters" class="more">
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
        <div class="filter-field">
          <label for="transaction-asset">资产</label>
          <AssetFilter v-if="filtersOpen" :code="params.asset_code"
                       :name="result?.results.find(row => row.asset_code === params.asset_code)?.asset_name"
                       @change="setParam('asset_code', $event)" />
        </div>
        <div class="filter-field">
          <label for="transaction-channel">渠道</label>
          <ChannelDropdown v-if="filtersOpen || params.channel_id" input-id="transaction-channel" filter-mode
                           :model-value="params.channel_id ? Number(params.channel_id) : null"
                           @invalid-filter="clearInvalidChannel"
                           @update:model-value="setParam('channel_id', $event == null ? '' : String($event))" />
        </div>
      </div>
    </form>
    <section :aria-busy="loading" aria-label="交易流水">
      <p v-if="loading" role="status">加载中…</p>
      <p v-else-if="error" role="alert">{{ error }} <button type="button" class="ghost-button" @click="load">重试</button></p>
      <EmptyState v-else-if="!result?.count" title="暂无交易记录" :description="Object.keys(params).length ? '可调整筛选条件查看其他流水。' : '点击「记一笔」添加首笔交易。'" />
      <template v-else>
        <div ref="table" class="table-wrap">
          <table>
            <thead><tr>
              <th :aria-sort="sortState('trade_date')"><button type="button" @click="sort('trade_date')">日期 {{ ordering === '-trade_date' ? '↓' : ordering === 'trade_date' ? '↑' : '↕' }}</button></th>
              <th>资产</th><th>类型</th><th>场所</th><th>渠道</th>
              <th class="number" :aria-sort="sortState('amount')"><button type="button" @click="sort('amount')">金额 {{ ordering === '-amount' ? '↓' : ordering === 'amount' ? '↑' : '↕' }}</button></th>
              <th class="number">份额</th><th class="number">价格</th><th class="number">手续费</th><th>状态</th><th>操作</th>
            </tr></thead>
            <tbody>
              <tr v-for="row in result.results" :key="row.id">
                <td><RouterLink :to="{ name: 'transaction-detail', params: { id: row.id }, query: route.query }">{{ row.trade_date }}</RouterLink><small v-if="row.failed_on">失败日 {{ row.failed_on }}</small><small v-else-if="row.confirm_date">确认日 {{ row.confirm_date }}</small></td>
                <td><RouterLink :to="assetDetailLocation(row.asset_code)">{{ row.asset_name }}</RouterLink><small>{{ row.asset_code }} · {{ row.currency }}</small></td>
                <td>{{ typeNames[row.type] }} <span class="badge" :class="row.source">{{ row.source === 'sip' ? '定投' : '手动' }}</span></td>
                <td><span class="badge" :class="row.venue">{{ row.venue === 'exchange' ? '场内' : '场外' }}</span></td>
                <td>{{ row.channel_name }}</td>
                <td class="number">{{ row.amount == null ? missingValue : originalMoney(row.amount, row.currency) }}
                  <small v-if="row.transfer_cost != null">重放结转 {{ originalMoney(row.transfer_cost, row.currency) }}</small>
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
                <td><TransactionActions :row="row" :busy="opening" @action="openAction" /></td>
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
.pending-panel { margin-bottom: 16px; padding-bottom: 16px; border-bottom: 1px solid var(--border); }
.pending-panel h3 { margin: 0 0 8px; font-size: 16px; }
.pending-panel h3 span { color: var(--text-muted); font-weight: normal; }
.pending-table { overflow: auto; background: var(--surface); }
.pending-table th, .pending-table td { padding: 6px 10px; }
.filters {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr)) auto;
  align-items: end;
  gap: 16px;
  margin-bottom: 14px;
  padding: 16px 20px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--surface);
  box-shadow: var(--shadow);
}

.filters label, .filter-field {
  display: grid;
  min-width: 0;
  gap: 6px;
  color: var(--text-muted);
  font-size: 13px;
  font-weight: 500;
}

.filters :deep(:is(input, select)) {
  width: 100%;
  min-width: 0;
  min-height: 38px;
  padding: 7px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text-strong);
  font-size: 14px;
  transition: border-color .15s, box-shadow .15s;
}

.filters :deep(:is(input, select)) { height: 38px; }
.filters :deep(:is(select, .asset-trigger)) {
  appearance: none;
  cursor: pointer;
  text-overflow: ellipsis;
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='16' height='16' viewBox='0 0 16 16'%3E%3Cpath d='m4 6 4 4 4-4' fill='none' stroke='%236b809e' stroke-width='1.6' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E");
  background-repeat: no-repeat;
  background-position: right 12px center;
  padding-right: 38px;
}

@media (forced-colors: active) {
  .filters :deep(select) { appearance: auto; background-image: none; }
}
.filters :deep(:is(input, select)):hover { border-color: var(--border-strong); }
.filters :deep(:is(input, select)):focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.filter-actions {
  display: flex;
  gap: 8px;
}

.filter-actions button {
  height: 38px;
  padding: 0 12px;
  border-radius: 8px;
  font-size: 14px;
  white-space: nowrap;
}

.filter-toggle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  border: 1px solid transparent;
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 500;
  cursor: pointer;
}

.filter-toggle::after {
  content: '';
  width: 6px;
  height: 6px;
  border: solid currentColor;
  border-width: 0 1.5px 1.5px 0;
  transform: translateY(-2px) rotate(45deg);
}

.filter-toggle:hover, .filter-toggle[aria-expanded="true"] { border-color: currentColor; }
.filter-toggle[aria-expanded="true"]::after { transform: translateY(2px) rotate(225deg); }

.more {
  grid-column: 1 / -1;
  display: grid;
  grid-template-columns: subgrid;
  align-items: start;
  padding-top: 14px;
  border-top: 1px solid var(--border);
}

@media (max-width: 1024px) {
  .filters {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px;
    padding: 14px;
  }

  .filter-actions { grid-column: 1 / -1; }
  .more { row-gap: 12px; }
}

@media (max-width: 768px) {
  :global(.app-main:has(> .transactions)) { padding-inline: 16px; }
  .filter-toggle { flex: 1; }
  .filters :deep(:is(input, select)) { padding-left: 6px; }
}

@media (max-width: 360px) {
  .filters { grid-template-columns: minmax(0, 1fr); }
}

nav { display: flex; flex-wrap: wrap; }
nav button { padding: 6px 9px; background: var(--surface); color: var(--text); border: 1px solid var(--border); border-radius: 6px; font: inherit; }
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
nav { margin-top: 14px; align-items: center; justify-content: end; gap: 6px; color: var(--text-muted); font-size: 13px; }
nav span:first-child { margin-right: auto; }
nav button:not(:disabled) { cursor: pointer; }
nav button[aria-current] { background: var(--accent-soft); color: var(--accent); border-color: var(--accent); }
nav button:disabled { opacity: 0.45; }
</style>
