<script setup lang="ts">
import { computed, ref } from 'vue'
import { ApiError } from '@/api/client'
import { restoreTransaction, voidTransaction } from '@/api/transactions'
import { createRequestId } from '@/utils/requestId'
import { originalMoney, shareCount } from '@/utils/numberDisplay'
import type {
  ReconciliationChoice,
  RestoreConflict,
  RestoreInput,
  Transaction,
  TransactionReceipt,
} from '@/types/transactions'
import { statusName } from './transactionDisplay'

const { row, restore } = defineProps<{ row: TransactionReceipt; restore: boolean }>()
const emit = defineEmits<{ close: []; saved: [row: Transaction]; missing: [] }>()
const busy = ref(false)
const error = ref('')
const review = ref<RestoreConflict | null>(null)
const choice = ref<ReconciliationChoice | null>(null)
const candidateId = ref<number | null>(null)
const replacement = computed(() => review.value?.replacement ??
  review.value?.candidates.find(item => item.id === candidateId.value))
const requestId = ref(createRequestId())
const choices = { original_only: '仅原笔扣款', replacement_only: '仅补位扣款', both: '两笔均扣款' } as const
const records = computed(() => review.value ? [review.value.original, replacement.value] : [row])
const title = computed(() => review.value ? '核对平台扣款' : restore ? '恢复为待确认' : row.status === 'pending' ? '作废交易' : '撤销交易')
const ready = computed(() => !busy.value && (!review.value || (review.value.can_reconcile && replacement.value && choice.value)))
function close() {
  if (!busy.value) emit('close')
}
function isReview(data: unknown): data is RestoreConflict {
  return !!data && typeof data === 'object' && 'original' in data && 'replacement' in data && 'can_reconcile' in data
}
async function submit() {
  if (!ready.value) return
  busy.value = true
  error.value = ''
  try {
    if (!restore) {
      const result = await voidTransaction(row.id, row.version)
      emit('saved', Array.isArray(result) ? result.find(item => item.id === row.id)! : result)
      return
    }
    const payload: RestoreInput = { void_id: row.restorable_void_id! }
    const pair = review.value
    if (pair && replacement.value && choice.value) {
      Object.assign(payload, {
        original_version: pair.original.version, replacement_version: replacement.value.version,
        replacement_id: replacement.value.id, decision: choice.value, client_request_id: requestId.value,
      })
    }
    emit('saved', await restoreTransaction(row.id, payload))
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) { emit('missing'); return }
    error.value = e instanceof Error ? e.message : '保存失败，请重试'
    if (e instanceof ApiError && e.status === 409 && isReview(e.data)) {
      review.value = e.data
      candidateId.value = null
      choice.value = null
      requestId.value = createRequestId()
    }
  } finally { busy.value = false }
}
</script>

<template>
  <Teleport to="body">
    <div class="backdrop" @click.self="close" @keydown.esc="close">
      <form role="dialog" aria-modal="true" aria-labelledby="change-title" @submit.prevent="submit">
        <h2 id="change-title">{{ title }}</h2>
        <p v-if="!restore && row.transfer_group">将同时撤销转出与转入两笔交易。撤销后两侧移除本次转移的份额与结转成本。</p>
        <p v-else-if="!restore">确认撤销该笔交易？撤销后不再计入持仓与收益。</p>
        <p v-else-if="!review">恢复后从原扣款日起计入在途，确认后计入已完成期数和累计已投。</p>
        <label v-if="review && review.candidates.length > 1" class="candidate">按平台流水核对补位扣款
          <select v-model="candidateId" :disabled="busy" @change="choice = null; requestId = createRequestId()">
            <option :value="null" disabled>选择补位交易</option>
            <option v-for="item in review.candidates" :key="item.id" :value="item.id">
              #{{ item.id }} · {{ item.trade_date }} · {{ originalMoney(item.amount!, item.currency) }} · {{ statusName(item) }}
            </option>
          </select>
        </label>
        <div class="records">
          <template v-for="(item, i) in records" :key="i">
            <article v-if="item">
              <strong>{{ review ? (i ? '补位' : '原笔') : item.asset_name }} #{{ item.id }}</strong>
              <p>{{ item.trade_date }} · {{ statusName(item) }}</p>
              <p>{{ item.channel_name }} · {{ item.venue === 'exchange' ? '场内' : '场外' }}</p>
              <p v-if="item.amount != null">{{ originalMoney(item.amount, item.currency) }}</p>
              <p v-if="item.transfer_group && item.shares != null">{{ shareCount(item.shares) }} 份</p>
            </article>
          </template>
          <article v-if="row.transfer_partner">
            <strong>对侧 #{{ row.transfer_partner.id }} · {{ row.transfer_partner.asset_name }}</strong>
            <p>{{ row.transfer_partner.channel_name }} · {{ row.transfer_partner.venue === 'exchange' ? '场内' : '场外' }}</p>
            <p v-if="row.transfer_partner.shares != null">{{ shareCount(row.transfer_partner.shares) }} 份</p>
          </article>
        </div>
        <fieldset v-if="review?.can_reconcile && replacement" :disabled="busy"><legend>平台账单显示</legend>
          <label v-for="(label, value) in choices" :key="value"><input v-model="choice" type="radio" name="deductions" :value="value" />{{ label }}</label>
        </fieldset>
        <p v-if="error" role="alert">{{ error }}</p>
        <footer><button type="button" autofocus :disabled="busy" @click="close">关闭</button>
          <button type="submit" :disabled="!ready">{{ busy ? '提交中…' : review ? '提交核对' : restore ? '确认恢复' : '确认撤销' }}</button></footer>
      </form>
    </div>
  </Teleport>
</template>

<style scoped>
.backdrop { position: fixed; inset: 0; padding: 12px; display: grid; place-items: center; z-index: 202; background: #0006; }
form { width: min(510px, 100%); box-sizing: border-box; max-height: 90dvh; overflow: auto; padding: 20px; color: var(--text); background: var(--surface); border-radius: 12px; }
h2, p { margin: 0 0 8px; }
.records { display: flex; gap: 10px; flex-wrap: wrap; margin: 14px 0; }
article { flex: 1 1 155px; padding: 10px; background: var(--surface-muted); border-radius: 6px; }
article p:last-child { margin: 0; }
fieldset { margin: 12px 0; border: 1px solid var(--border); }
label { display: inline-flex; align-items: center; gap: 4px; margin: 5px; }
.candidate { display: grid; grid-template-columns: minmax(0, 1fr); }
.candidate select {
  min-width: 0;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background-color: var(--surface);
  color: var(--text);
  font: inherit;
}
footer { display: flex; justify-content: end; gap: 8px; }
button { padding: 6px 12px; background: var(--surface); color: var(--text); border: 1px solid var(--border); border-radius: 6px; cursor: pointer; }
button[type="submit"]:enabled { background: var(--accent); color: white; }
button:disabled { opacity: .55; cursor: default; }
</style>
