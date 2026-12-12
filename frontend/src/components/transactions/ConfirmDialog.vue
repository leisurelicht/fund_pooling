<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ApiError } from '@/api/client'
import { confirmTransaction, estimateConfirmation } from '@/api/portfolio'
import { createRequestId } from '@/components/overview/holdingAction'
import { fixedDecimal, roundHalfUp, scaled, tradePreview } from '@/components/overview/tradePreview'
import { originalMoney, shareCount } from '@/components/shared/numberDisplay'
import type { ConfirmationInput, Transaction, TransactionReceipt } from '@/types/portfolio'

const props = defineProps<{ row: TransactionReceipt }>()
const emit = defineEmits<{ close: []; saved: [row: Transaction]; reload: []; missing: [] }>()
const row = props.row
const buy = row.type === 'buy'
const continued = row.receipts.length > 0
const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date())
const outcome = ref<'full' | 'partial' | 'failed' | 'cancel_remainder'>('full')
const remaining = row.remaining_shares ?? row.shares ?? ''
const lastDay = row.receipts.at(-1)?.confirm_date ?? row.trade_date
const form = reactive({
  t: row.effective_application_date ?? '', day: buy ? row.expected_confirm_date ?? '' : '',
  failed: '', cancelled: '', amount: '', shares: buy ? row.shares ?? '' : '',
  remainder: '' as '' | 'defer' | 'cancel',
})
const estimated = ref(row.expected_confirm_date ?? '')
const estimateError = ref('')
const estimateBusy = ref(false)
const dateEdited = ref(false)
watch(() => form.t, async (day, _, clean) => {
  let current = true
  clean(() => { current = false })
  estimated.value = ''; estimateError.value = ''; estimateBusy.value = false
  if (!buy) return
  if (!dateEdited.value) form.day = ''
  if (!day) return
  estimateBusy.value = true
  try {
    const response = await estimateConfirmation(row.id, day)
    if (current) {
      estimated.value = response.expected_confirm_date ?? ''
      if (!dateEdited.value) form.day = estimated.value
    }
  } catch {
    if (current) estimateError.value = '预计确认日读取失败，请按平台记录填写实际日期。'
  } finally {
    if (current) estimateBusy.value = false
  }
})
const partial = computed(() => outcome.value === 'partial')
const units = computed(() => buy || partial.value ? form.shares : remaining)
const amount = computed(() => partial.value ? form.amount : row.amount ?? '')
const paid = scaled(row.amount ?? '', 2, 18)
const confirmed = computed(() => scaled(amount.value, 2, 18))
// Only the first full redemption can inherit the application's fee. Each draft
// keeps the platform facts used to calculate its own net when switching outcomes.
const fullFill = reactive({
  nav: continued ? '' : row.nav ?? '',
  fee: continued ? '' : row.fee ?? (buy ? '0' : ''),
  fx: continued && row.currency !== 'CNY' ? '' : row.fx_rate,
  reportedNet: null as string | null,
})
const partialFill = reactive({ ...fullFill, fee: '' })
const fill = computed(() => !buy && partial.value ? partialFill : fullFill)
const fee = computed(() => scaled(fill.value.fee, 2, 12))
const nav = computed(() => scaled(fill.value.nav, 4, 12))
const shares = computed(() => scaled(units.value, 4, 18))
const gross = computed(() => shares.value && nav.value ? roundHalfUp(shares.value * nav.value, 1_000_000n) : null)
const netReference = computed(() => {
  if (gross.value == null || fee.value == null || gross.value < fee.value) return ''
  return fixedDecimal(gross.value - fee.value, 2)
})
const net = computed({
  get: () => fill.value.reportedNet ?? netReference.value,
  set: (value: string) => { fill.value.reportedNet = value || null },
})
const refund = computed(() => paid != null && confirmed.value != null && paid >= confirmed.value
  ? fixedDecimal(paid - confirmed.value, 2) : '')
const referenceShares = computed(() => tradePreview('buy', {
  venue: 'otc', amount: amount.value, shares: '', nav: fill.value.nav, fee: fill.value.fee,
}))
const minimumDay = computed(() => [continued ? lastDay : '', form.t || row.trade_date].sort().at(-1)!)
const validation = computed(() => {
  if (outcome.value === 'failed') return form.failed && form.failed >= row.trade_date && form.failed <= today
    ? '' : '请填写平台失败日期。'
  if (outcome.value === 'cancel_remainder') return form.cancelled && form.cancelled >= lastDay && form.cancelled <= today
    ? '' : '请填写最近成交日至今天之间的取消日。'
  if (buy && (!confirmed.value || paid == null || confirmed.value > paid || (partial.value && confirmed.value >= paid))) return '请核对含费确认金额。'
  if (!shares.value) return '请填写平台实际成交份额。'
  if (!nav.value) return '请填写平台成交净值。'
  if (fill.value.fee && fee.value == null) return '请填写有效的非负手续费。'
  if (buy && (fee.value ?? 0n) >= confirmed.value!) return '申购费须小于确认金额。'
  if (!buy && partial.value && shares.value >= scaled(remaining, 4, 18)!) return '部分成交份额须小于待办理份额。'
  if (!buy && partial.value && !form.remainder) return '请选择剩余份额处理方式。'
  if (!buy && scaled(net.value, 2, 18) == null) return '请填写净赎回款或可计算净款的赎回费。'
  if (!buy && !scaled(fill.value.fx, 6, 18)) return '请填写正的成交汇率。'
  if (!form.day || form.day < minimumDay.value || form.day > today) return '请核对平台实际确认日。'
  return ''
})
const key = createRequestId()
const busy = ref(false)
const error = ref('')
const stale = ref(false)
function payload(): ConfirmationInput {
  if (outcome.value === 'failed') return { outcome: 'failed', failed_on: form.failed, version: row.version }
  if (outcome.value === 'cancel_remainder') return { outcome: 'cancel_remainder', cancelled_on: form.cancelled,
    version: row.version, client_request_id: key }
  const base: ConfirmationInput = { version: row.version, confirm_date: form.day, shares: units.value, nav: fill.value.nav,
    effective_application_date: !continued && form.t !== (row.effective_application_date ?? '') ? form.t || null : undefined }
  if (buy) return { ...base, confirmed_amount: amount.value, fee: fill.value.fee || '0' }
  return { ...base, client_request_id: key, net_proceeds: net.value, fee: fill.value.fee || null,
    fx_rate: fill.value.fx, remainder_action: partial.value && form.remainder ? form.remainder : undefined }
}
async function submit() {
  if (busy.value || stale.value || validation.value) return
  busy.value = true; error.value = ''
  try { emit('saved', await confirmTransaction(row.id, payload())) }
  catch (e) {
    if (e instanceof ApiError && e.status === 404) { emit('missing'); return }
    error.value = e instanceof Error ? e.message : '登记失败'
    stale.value = e instanceof ApiError && e.status === 409
  } finally { busy.value = false }
}
</script>

<template>
  <Teleport to="body">
    <div class="confirm-backdrop" @click.self="!busy && emit('close')" @keydown.esc="!busy && emit('close')">
      <section class="confirm-panel" role="dialog" aria-modal="true" aria-labelledby="confirm-title">
        <h2 id="confirm-title">{{ continued ? '登记剩余结果' : '确认交易' }}</h2>
        <p>{{ row.asset_name }} · {{ row.channel_name }} · {{ row.source === 'sip' ? '定投' : '手动' }}{{ buy ? '申购' : '赎回' }}</p>
        <p>{{ buy ? '实扣' : '原申请' }} {{ buy ? originalMoney(row.amount!, row.currency) : shareCount(row.shares!) + ' 份' }} · {{ row.trade_date }}</p>
        <p v-if="continued">待办理 {{ shareCount(remaining) }} 份</p>
        <form @submit.prevent="submit">
          <fieldset :disabled="busy || stale">
            <label>平台结果
              <select v-model="outcome" autofocus>
                <option value="full">全额确认</option><option value="partial">部分确认</option>
                <option v-if="!continued" value="failed">{{ buy ? '申购失败，全额应退' : '赎回失败' }}</option>
                <option v-if="continued" value="cancel_remainder">剩余份额已取消</option>
              </select>
            </label>
            <template v-if="outcome === 'failed'">
              <label>平台失败日期<input v-model="form.failed" type="date" :min="row.trade_date" :max="today" /></label>
              <p>{{ buy ? '全额应退 ' + originalMoney(row.amount!, row.currency) : '成交 0 份，净赎回款为 0。' }}</p>
            </template>
            <template v-else-if="outcome === 'cancel_remainder'">
              <label>平台取消日<input v-model="form.cancelled" type="date" :min="lastDay" :max="today" /></label>
              <p>取消后释放 {{ shareCount(remaining) }} 份。</p>
            </template>
            <template v-else>
              <label v-if="!continued">有效申请日 T<input v-model="form.t" type="date" :max="today" /></label>
              <label>{{ buy ? '份额确认日' : '赎回确认日' }}<input v-model="form.day" type="date" :min="minimumDay" :max="today" @input="dateEdited = true" /></label>
              <small v-if="buy && estimateBusy">正在读取预计确认日…</small>
              <small v-else-if="buy && estimated">预计确认日 {{ estimated }}</small>
              <small v-else-if="estimateError">{{ estimateError }}</small>
              <label v-if="buy && partial">含费确认金额<input v-model="form.amount" inputmode="decimal" /></label>
              <label v-if="buy || partial">实际成交份额<input v-model="form.shares" inputmode="decimal" :aria-invalid="!shares" /></label>
              <label>成交净值<input v-model="fill.nav" inputmode="decimal" :aria-invalid="!nav" /></label>
              <label>{{ buy ? '实际申购费' : '赎回费' }}<input v-model="fill.fee" inputmode="decimal" :placeholder="buy ? '0' : '未提供可留空，免收填 0.00'" /></label>
              <template v-if="!buy">
                <label v-if="row.currency !== 'CNY'">本次成交汇率<input v-model="fill.fx" inputmode="decimal" /></label>
                <label>净赎回款<input v-model="net" inputmode="decimal" /></label>
                <label v-if="partial">剩余份额处理<select v-model="form.remainder">
                  <option value="">请选择</option><option value="defer">延期办理</option><option value="cancel">余量已取消</option>
                </select></label>
              </template>
              <aside>
                <template v-if="buy">
                  <div v-if="refund">应退金额 {{ originalMoney(refund, row.currency) }}</div>
                  <div v-if="referenceShares">{{ referenceShares }} 份</div>
                </template>
                <template v-else>
                  <div>本次成交 {{ units || '—' }} 份</div>
                  <div v-if="gross != null">成交毛额 {{ originalMoney(fixedDecimal(gross, 2), row.currency) }}</div>
                  <div v-if="netReference">参考净赎回款 {{ originalMoney(netReference, row.currency) }}</div>
                </template>
                <div v-if="row.nav || (buy && row.shares)">原记录：{{ row.nav ? '净值 ' + row.nav : '' }} {{ buy && row.shares ? '份额 ' + row.shares : '' }}</div>
              </aside>
            </template>
          </fieldset>
          <p v-if="error" role="alert">{{ error }} <button v-if="stale" type="button" @click="emit('reload')">重新核对</button></p>
          <p v-else-if="validation" class="hint">{{ validation }}</p>
          <footer><button type="button" :disabled="busy" @click="emit('close')">取消</button>
            <button type="submit" :disabled="!!validation || busy || stale">{{ busy ? '登记中…' : '确认登记' }}</button></footer>
        </form>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.confirm-backdrop { position: fixed; inset: 0; display: grid; place-items: center; padding: 12px; z-index: 202; background: #0006; }
.confirm-panel { max-height: 90dvh; overflow: auto; width: min(100%, 440px); padding: 20px; border-radius: 12px; background: var(--surface); color: var(--text); }
h2 { margin: 0; font-size: 20px; }
p { margin: 8px 0; }
fieldset { display: grid; gap: 8px; padding: 0; margin: 16px 0; border: 0; }
label { display: grid; grid-template-columns: 8em 1fr; align-items: center; gap: 8px; }
input, select, button { min-width: 0; border: 1px solid var(--border); border-radius: 6px; padding: 6px 8px; background: var(--surface); color: var(--text); font: inherit; }
aside { background: var(--surface-muted); padding: 8px; border-radius: 6px; }
small, aside, .hint { font-size: 13px; color: var(--text-muted); }
[role=alert] { color: var(--error); }
footer { margin-top: 14px; display: flex; gap: 8px; justify-content: end; }
button { cursor: pointer; }
button[type=submit] { color: white; background: var(--accent); }
button:disabled { opacity: .55; cursor: default; }
</style>
