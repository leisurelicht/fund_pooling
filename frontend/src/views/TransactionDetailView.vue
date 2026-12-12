<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ApiError } from '@/api/client'
import { fetchTransaction } from '@/api/portfolio'
import { session } from '@/auth/session'
import { originalMoney, shareCount } from '@/components/shared/numberDisplay'
import TransactionHistory from '@/components/transactions/TransactionHistory.vue'
import ReceiptDialog from '@/components/transactions/ReceiptDialog.vue'
import { statusName, typeNames } from '@/components/transactions/transactionDisplay'
import { ledgerRevision } from '@/composables/useRecordEntry'
import type { TransactionReceipt } from '@/types/portfolio'

const route = useRoute()
const row = ref<TransactionReceipt | null>(null)
const error = ref('')
const receipt = ref(false)
const retry = ref(0)
const otcTrade = computed(() => row.value?.venue === 'otc' && ['buy', 'sell'].includes(row.value.type))
watch([() => route.params.id, () => session.user, ledgerRevision, retry], async ([id, owner], _, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  row.value = null
  error.value = ''
  receipt.value = false
  if (!owner || !id) return
  try {
    const result = await fetchTransaction(Number(id))
    if (current) row.value = result
  } catch (e) {
    if (!current) return
    error.value = e instanceof ApiError && e.status === 404 ? '该流水已删除或已无法访问。'
      : e instanceof Error ? e.message : '交易读取失败'
  }
}, { immediate: true })
</script>

<template>
  <main class="page">
    <RouterLink :to="{ name: 'transactions', query: route.query }">返回交易流水</RouterLink>
    <h2>交易详情</h2>
    <p v-if="error" role="alert">{{ error }} <button type="button" @click="retry++">重试</button></p>
    <p v-else-if="!row" role="status">正在读取交易…</p>
    <template v-else>
      <h3>{{ row.asset_name }} · {{ typeNames[row.type] }} #{{ row.id }}</h3>
      <dl>
        <dt>资产代码</dt><dd>{{ row.asset_code }}</dd>
        <dt>渠道与场所</dt><dd>{{ row.channel_name }} · {{ row.venue === 'exchange' ? '场内' : '场外' }}</dd>
        <dt>交易日期</dt><dd>{{ row.trade_date }}</dd>
        <dt v-if="row.effective_application_date">有效申请日</dt><dd v-if="row.effective_application_date">{{ row.effective_application_date }}</dd>
        <template v-if="row.confirm_date"><dt>确认日</dt><dd>{{ row.confirm_date }}</dd></template>
        <template v-if="row.failed_on"><dt>失败日</dt><dd>{{ row.failed_on }}</dd></template>
        <dt>来源</dt><dd>{{ row.source === 'sip' ? '定投' : '手动' }}<span v-if="row.sip_plan_id"> · 计划 #{{ row.sip_plan_id }}</span></dd>
        <dt>状态</dt><dd>{{ statusName(row) }}</dd>
        <dt>{{ row.transfer_group ? '录入结转成本' : '金额' }}</dt><dd>{{ row.amount == null ? '待定' : originalMoney(row.amount, row.currency) }}</dd>
        <dt>份额</dt><dd>{{ row.shares == null ? '待定' : shareCount(row.shares) }}</dd>
        <dt>价格</dt><dd>{{ row.nav ?? '—' }}</dd>
        <dt>手续费</dt><dd>{{ row.fee == null ? '未提供' : originalMoney(row.fee, row.currency) }}</dd>
        <template v-if="row.net_proceeds != null"><dt>净款</dt><dd>{{ originalMoney(row.net_proceeds, row.currency) }}</dd></template>
        <dt>币种与成交汇率</dt><dd>{{ row.currency }} · {{ row.fx_rate }}</dd>
        <template v-if="row.realized_gain != null"><dt>历史已实现收益</dt><dd>{{ originalMoney(row.realized_gain, 'CNY') }}</dd></template>
        <template v-if="row.transfer_cost != null"><dt>重放结转成本</dt><dd>{{ originalMoney(row.transfer_cost, row.currency) }}</dd></template>
        <template v-if="row.transfer_group"><dt>转移组</dt><dd>{{ row.transfer_group }}</dd></template>
        <template v-if="row.transfer_partner"><dt>对侧流水</dt><dd><RouterLink :to="{ name: 'transaction-detail', params: { id: row.transfer_partner.id }, query: route.query }">#{{ row.transfer_partner.id }} · {{ row.transfer_partner.channel_name }}</RouterLink></dd></template>
        <dt>备注</dt><dd>{{ row.notes || '—' }}</dd>
      </dl>
      <TransactionHistory v-if="row.status_changes.length || row.reconciliations.length" :row="row" />
      <button v-if="otcTrade" type="button" @click="receipt = true">查看回单</button>
      <ReceiptDialog v-if="receipt" :row="row" @close="receipt = false" />
    </template>
  </main>
</template>

<style scoped>
.page { color: var(--text); }
dl { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 8px 20px; }
dd { margin: 0; overflow-wrap: anywhere; white-space: pre-wrap; }
dt { color: var(--text-muted); }
</style>
