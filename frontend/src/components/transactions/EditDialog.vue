<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { ApiError } from '@/api/client'
import { deleteTransaction, updateTransaction } from '@/api/portfolio'
import { tradePreview } from '@/components/overview/tradePreview'
import { shanghaiDate } from '@/composables/useRecordEntry'
import type { LedgerReceipt, TransactionReceipt, TransactionUpdate } from '@/types/portfolio'
import { typeNames } from './transactionDisplay'

const { row, deleting } = defineProps<{ row: TransactionReceipt; deleting: boolean }>()
const emit = defineEmits<{ close: []; saved: [row: LedgerReceipt]; reload: []; missing: [] }>()
const sip = row.source === 'sip'
const title = deleting ? '删除交易' : sip ? '改实扣金额' : '修改交易'
const buy = row.type === 'buy'
const form = reactive({
  amount: row.amount ?? '', shares: row.shares ?? '', nav: row.nav ?? '', fee: row.fee ?? '',
  fx_rate: row.fx_rate, venue: row.venue, trade_date: row.trade_date,
  effective_application_date: row.effective_application_date ?? '', notes: row.notes ?? '',
})
const otc = computed(() => form.venue === 'otc')
const preview = computed(() => tradePreview(row.type, form))
const busy = ref(false)
const error = ref('')
const stale = ref(false)
function close() { if (!busy.value) emit('close') }

async function submit() {
  if (busy.value || stale.value) return
  busy.value = true
  error.value = ''
  try {
    if (deleting) {
      const receipt = await deleteTransaction(row.id, row.version, true)
      emit('saved', { ...receipt, deleted: true })
    } else {
      const data: TransactionUpdate = sip ? { amount: form.amount } : {
        amount: form.amount || null, shares: form.shares || null, nav: form.nav || null, fee: form.fee || null,
        fx_rate: form.fx_rate, venue: form.venue, trade_date: form.trade_date, notes: form.notes,
        effective_application_date: otc.value ? form.effective_application_date || null : null,
      }
      emit('saved', await updateTransaction(row.id, data, row.version))
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : '保存失败，请重试'
    if (e instanceof ApiError) {
      if (e.status === 404) { emit('missing'); return }
      const historyConflict = e.data && typeof e.data === 'object' && 'transaction_id' in e.data
      stale.value = e.status === 409 && !historyConflict
    }
  } finally { busy.value = false }
}
</script>

<template>
  <Teleport to="body">
    <div class="backdrop" @click.self="close" @keydown.esc="close">
      <form role="dialog" aria-modal="true" aria-labelledby="edit-title" @submit.prevent="submit">
        <h2 id="edit-title">{{ title }}</h2>
        <p>{{ row.asset_name }}（{{ row.asset_code }}） · {{ row.channel_name }} · {{ typeNames[row.type] }} #{{ row.id }}</p>
        <p v-if="deleting">删除后无法恢复，确定删除？</p>
        <fieldset v-else :disabled="busy || stale">
          <template v-if="!sip">
            <label>场所<select v-model="form.venue"><option value="otc">场外</option><option value="exchange" :disabled="!row.asset_is_listed">场内</option></select></label>
            <label>交易日期<input v-model="form.trade_date" type="date" :max="shanghaiDate()" required /></label>
            <label v-if="otc">有效申请日<input v-model="form.effective_application_date" type="date" /></label>
          </template>
          <label>{{ sip ? '实扣金额（含申购费）' : buy ? '实付金额（含费）' : '成交毛额' }}（{{ row.currency }}）
            <input v-model="form.amount" inputmode="decimal" :required="sip || (buy && otc)" />
          </label>
          <p v-if="sip">扣款日 {{ row.trade_date }} · 其中申购费 {{ row.fee }} {{ row.currency }}</p>
          <template v-else>
            <label>{{ !buy && otc ? '申请份额' : '份额' }}<input v-model="form.shares" inputmode="decimal" :required="!buy && otc" /></label>
            <label>{{ otc ? '净值' : '成交价' }}<input v-model="form.nav" inputmode="decimal" :required="!otc" /></label>
            <label>{{ buy && otc ? '其中申购费' : '手续费' }}<input v-model="form.fee" inputmode="decimal" /></label>
            <label v-if="row.currency !== 'CNY'">成交汇率<input v-model="form.fx_rate" inputmode="decimal" required /></label>
            <p v-if="preview">{{ preview }}</p>
            <p v-if="!otc">保存后按场内成交入账。</p>
            <label>备注<textarea v-model="form.notes" rows="2" /></label>
          </template>
        </fieldset>
        <p v-if="error" role="alert">{{ error }}</p>
        <footer>
          <button type="button" :disabled="busy" @click="close">取消</button>
          <button v-if="stale" type="button" @click="emit('reload')">重新核对</button>
          <button v-else type="submit" :disabled="busy">{{ busy ? '提交中…' : deleting ? '确认删除' : '保存' }}</button>
        </footer>
      </form>
    </div>
  </Teleport>
</template>

<style scoped>
.backdrop { position: fixed; inset: 0; display: grid; place-items: center; padding: 12px; background: #0006; z-index: 202; }
form { width: min(460px, 100%); max-height: 90dvh; overflow: auto; padding: 20px; box-sizing: border-box; color: var(--text); background: var(--surface); border-radius: 12px; }
h2, p { margin: 0 0 10px; }
fieldset { display: grid; gap: 10px; border: 0; margin: 16px 0; padding: 0; }
label { display: grid; gap: 4px; font-size: 14px; }
input, select, textarea, button { background: var(--surface); color: var(--text); padding: 7px 10px; border: 1px solid var(--border); border-radius: 6px; font: inherit; }
footer { display: flex; justify-content: end; gap: 8px; margin-top: 14px; }
button { cursor: pointer; }
button[type=submit] { color: white; background: var(--accent); }
[role=alert] { color: var(--error); }
</style>
