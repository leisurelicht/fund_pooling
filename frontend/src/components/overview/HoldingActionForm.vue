<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { fetchHoldingOptions } from '@/api/portfolio'
import type { HoldingAction, HoldingOption, TransactionInput } from '@/types/portfolio'
import { actionPayload, suggestedRate } from './holdingAction'

const props = defineProps<{ kind: HoldingAction; requestId: string; busy: boolean; pending: boolean; error: string }>()
const emit = defineEmits<{ save: [data: TransactionInput]; cancel: [] }>()
const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date())
const fields = reactive({ date: today, amount: '', shares: '', nav: '', rate: '', notes: '' })
const rows = ref<HoldingOption[]>([])
const selected = ref<HoldingOption | null>(null)
const loading = ref(false)
const loadError = ref('')

watch(() => fields.date, async (day, _, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  selected.value = null
  rows.value = []
  loadError.value = ''
  loading.value = false
  if (!day || day > today) return
  loading.value = true
  try {
    const result = await fetchHoldingOptions(day)
    if (current) {
      rows.value = result
      if (result.length === 1) selected.value = result[0]!
    }
  } catch (e) {
    if (current) loadError.value = e instanceof Error ? e.message : '持仓加载失败'
  } finally {
    if (current) loading.value = false
  }
}, { immediate: true })

watch(selected, row => { fields.rate = suggestedRate(row) })

function submit() {
  if (!selected.value || props.busy || props.pending || loading.value) return
  emit('save', actionPayload(props.kind, selected.value, fields, props.requestId))
}
</script>

<template>
  <form @submit.prevent="submit">
    <fieldset :disabled="busy || pending">
      <label>交易日期<input v-model="fields.date" type="date" :max="today" required /></label>
      <div class="holding-field">
        <label for="re-holding">持仓</label>
        <select id="re-holding" v-model="selected" :disabled="loading || !rows.length" required>
          <option :value="null" disabled>{{ loading ? '正在读取持仓…' : rows.length ? '选择持仓' : '当日没有持仓' }}</option>
          <option v-for="row in rows" :key="JSON.stringify([row.asset_code, row.channel_id, row.venue])" :value="row">
            {{ row.asset_name }}（{{ row.asset_code }}）· {{ row.channel_name }} · {{ row.venue === 'exchange' ? '场内' : '场外' }} · {{ row.currency }}
          </option>
        </select>
      </div>
      <template v-if="selected">
        <label v-if="kind !== 'share_adjustment'">分红金额（{{ selected.currency }}）
          <input v-model="fields.amount" inputmode="decimal" pattern="[0-9]+(\.[0-9]{1,2})?" required />
        </label>
        <label v-if="kind !== 'cash_dividend'">
          {{ kind === 'share_adjustment' ? '份额增量（增加填正数，减少填负数）' : '再投份额' }}
          <input v-model="fields.shares" inputmode="text" :pattern="kind === 'share_adjustment' ? '-?[0-9]+(\\.[0-9]{1,4})?' : '[0-9]+(\\.[0-9]{1,4})?'" required />
        </label>
        <label v-if="kind === 'reinvest_dividend'">再投净值（{{ selected.currency }}）
          <input v-model="fields.nav" inputmode="decimal" pattern="[0-9]+(\.[0-9]{1,4})?" required />
        </label>
        <label v-if="selected.currency !== 'CNY'">成交汇率（每 1 {{ selected.currency }} 折合人民币）
          <input v-model="fields.rate" inputmode="decimal" pattern="[0-9]+(\.[0-9]{1,6})?" required />
        </label>
        <label>备注<textarea v-model="fields.notes" rows="2" /></label>
      </template>
      <p v-if="loadError || error" role="alert">{{ loadError || error }}</p>
      <div v-if="!pending" class="actions">
        <button type="button" @click="emit('cancel')">取消</button>
        <button type="submit" :disabled="!selected || loading || busy">{{ busy ? '保存中…' : '提交' }}</button>
      </div>
    </fieldset>
  </form>
</template>

<style scoped>
fieldset { display: grid; gap: 16px; padding: 0 0 12px; margin: 0; border: 0; min-width: 0; }
.holding-field, label { display: grid; gap: 6px; color: var(--text-muted); font-size: 13px; }
input, select, textarea, button { padding: 8px 12px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface); color: var(--text-strong); font: inherit; }
.actions { display: flex; gap: 10px; }
button { flex: 1; cursor: pointer; }
button[type=submit] { background: var(--accent); color: white; }
button:disabled { opacity: .5; cursor: default; }
[role=alert] { color: var(--down); margin: 0; }
</style>
