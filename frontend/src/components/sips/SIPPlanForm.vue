<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ApiError } from '@/api/client'
import { createSipPlan, fetchSipPlans, updateSipPlan } from '@/api/portfolio'
import { session } from '@/auth/session'
import { createRequestId } from '@/utils/requestId'
import ChannelDropdown from '@/components/shared/ChannelDropdown.vue'
import { shanghaiDate } from '@/utils/date'
import type { Asset } from '@/types/marketData'
import type { SIPPlan, SIPPlanTerms } from '@/types/portfolio'
import SIPAssetSelect from './SIPAssetSelect.vue'
import SIPTermsSummary from './SIPTermsSummary.vue'
import type { SIPCreateAttempt } from './createRecovery'
import { statusLabel } from './planDisplay'

const { plan, recovery, recovered, lookupError } = defineProps<{
  plan: SIPPlan | null; recovery: SIPCreateAttempt | null; recovered: SIPPlan | null; lookupError: string
}>()
const emit = defineEmits<{
  close: [id?: number]; saved: [id: number]; remember: [attempt: SIPCreateAttempt | null]; uncertain: []; another: []
}>()
const dialog = ref<HTMLDialogElement | null>(null)
onMounted(() => dialog.value?.showModal())

const channelKey = `sip-last-channel:${session.user?.id}`
function lastChannel(): number | null {
  try { return Number(localStorage.getItem(channelKey)) || null } catch { return null }
}
const asset = ref<Asset | null>(null)
const preferredChannel = plan ? null : lastChannel()
const channel = ref<number | null>(null)
const channelName = ref('')
const amount = ref(plan?.amount ?? '')
const frequency = ref<SIPPlan['frequency']>(plan?.frequency ?? 'weekly')
const weekdays = [...'一二三四五六日']
const weekDay = ref(plan?.frequency === 'weekly' || plan?.frequency === 'biweekly' ? plan.deduction_day ?? 1 : 1)
const monthDay = ref(plan?.frequency === 'monthly' ? plan.deduction_day ?? 1 : 1)
const strategy = ref<SIPPlan['on_non_trading']>(plan?.on_non_trading ?? 'postpone')
const start = ref(plan?.start_date ?? shanghaiDate())
const endType = ref<SIPPlan['end_type']>(plan?.end_type ?? 'unlimited')
const count = ref(plan?.end_count?.toString() ?? '')
const end = ref(plan?.end_date ?? '')
const currency = computed(() => plan?.currency ?? asset.value?.currency)
const busy = ref(false)
const error = ref('')
const reviewEdit = ref(false)
const currentPlan = ref<SIPPlan | null>(null)
const attemptedTerms = ref<SIPPlanTerms | null>(null)
const createKey = plan ? '' : createRequestId()
const verifiedMatch = computed(() => currentPlan.value && attemptedTerms.value && sameTerms(currentPlan.value, attemptedTerms.value))

function close() {
  if (!busy.value) emit('close', plan && attemptedTerms.value ? plan.id : undefined)
}
function recordCreate(channelId: number) {
  try { localStorage.setItem(channelKey, String(channelId)) } catch { /* Storage is optional. */ }
}
function sameTerms(row: SIPPlan, terms: SIPPlanTerms) {
  return Number(row.amount) === Number(terms.amount) && row.frequency === terms.frequency &&
    row.deduction_day === terms.deduction_day && row.on_non_trading === terms.on_non_trading &&
    row.end_type === terms.end_type && row.end_count === terms.end_count && row.end_date === terms.end_date
}
async function checkEdit() {
  if (!plan || !attemptedTerms.value) return
  reviewEdit.value = true
  busy.value = true
  try {
    const data = await fetchSipPlans({ locate: plan.id })
    const row = data.results.find(item => item.id === plan.id)
    if (!row) {
      error.value = '当前账本已找不到这个计划。'
    } else if (sameTerms(row, attemptedTerms.value)) {
      currentPlan.value = row
      error.value = '已核对，当前条款与本次提交一致。'
    } else if (row.version === plan.version && row.status !== 'ended') {
      reviewEdit.value = false
      error.value = '当前计划仍为原版本，可以重试保存。'
    } else {
      currentPlan.value = row
      error.value = '计划已更新，请核对当前条款。'
    }
  } catch {
    error.value = '暂时无法核对修改结果，请稍后查询当前计划。'
  } finally {
    busy.value = false
  }
}
async function submitCreate(attempt: SIPCreateAttempt) {
  try {
    const created = await createSipPlan(attempt.payload, attempt.key)
    recordCreate(created.channel_id)
    emit('saved', created.id)
  } catch (e) {
    if (e instanceof ApiError && e.status < 500 && e.status !== 409) {
      error.value = e.message
      if (!recovery || e.status === 400) emit('remember', null)
    } else {
      error.value = '未收到本次创建结果，已保留原请求。'
      emit('uncertain')
    }
  }
}
async function retryCreate() {
  if (!recovery || busy.value) return
  busy.value = true
  try { await submitCreate(recovery) } finally { busy.value = false }
}
function acceptRecovered() {
  if (!recovered) return
  recordCreate(recovered.channel_id)
  emit('saved', recovered.id)
}
async function submit() {
  if (busy.value || reviewEdit.value || recovery) return
  if (!plan && (!asset.value || !channel.value)) {
    error.value = '请选择资产和未归档的渠道'
    return
  }
  const terms: SIPPlanTerms = {
    amount: amount.value,
    frequency: frequency.value,
    deduction_day: frequency.value === 'daily' ? null : frequency.value === 'monthly' ? monthDay.value : weekDay.value,
    on_non_trading: frequency.value === 'daily' ? 'postpone' : strategy.value,
    end_type: endType.value,
    end_count: endType.value === 'by_count' ? Number(count.value) : null,
    end_date: endType.value === 'by_date' ? end.value : null,
  }
  busy.value = true
  error.value = ''
  try {
    if (plan) {
      attemptedTerms.value = terms
      const updated = await updateSipPlan(plan.id, terms, plan.version)
      emit('saved', updated.id)
    } else if (asset.value && channel.value) {
      const attempt = {
        key: createKey, assetName: asset.value.name, currency: asset.value.currency, channelName: channelName.value,
        payload: { ...terms, asset_code: asset.value.code, channel_id: channel.value, start_date: start.value },
      }
      emit('remember', attempt)
      await submitCreate(attempt)
    }
  } catch (e) {
    if (!(e instanceof ApiError) || e.status >= 500 || e.status === 409 || e.status === 404) {
      error.value = '正在核对服务器上的计划。'
      await checkEdit()
    } else {
      error.value = e.message
      attemptedTerms.value = null
    }
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" aria-labelledby="sip-form-title" @cancel.prevent="close" @click.self="close">
      <form @submit.prevent="submit">
        <h2 id="sip-form-title">{{ recovery ? '核对上次新建' : plan ? '修改定投计划' : '新建定投计划' }}</h2>
        <template v-if="recovery">
          <p role="status">{{ recovered ? `已查到上次新建的计划 #${recovered.id}（${statusLabel[recovered.status]}）。当前条款如下。` : (lookupError || '上次新建结果待核对，重试将沿用原请求。') }}</p>
          <SIPTermsSummary :terms="recovered ?? recovery.payload" :asset-name="recovered?.asset_name ?? recovery.assetName"
            :channel-name="recovered?.channel_name ?? recovery.channelName" :currency="recovered?.currency ?? recovery.currency" />
          <p v-if="!recovered" class="recovery-note">放弃本次会清除重试记录。如果原请求稍后保存，另建的计划会与它同时存在。</p>
        </template>
        <template v-else-if="reviewEdit">
          <p v-if="currentPlan">当前计划 #{{ currentPlan.id }} · {{ statusLabel[currentPlan.status] }}</p>
          <SIPTermsSummary v-if="currentPlan" :terms="currentPlan" :asset-name="currentPlan.asset_name"
            :channel-name="currentPlan.channel_name" :currency="currentPlan.currency" />
        </template>
        <fieldset v-else :disabled="busy">
          <template v-if="plan">
            <label>资产<input :value="`${plan.asset_code} ${plan.asset_name}`" disabled /></label>
            <label>渠道<input :value="plan.channel_name" disabled /></label>
          </template>
          <template v-else>
            <SIPAssetSelect v-model="asset" />
            <label for="sip-channel">渠道</label>
            <ChannelDropdown :model-value="channel ?? preferredChannel" input-id="sip-channel" @update:model-value="channel = $event" @select="channelName = $event?.name ?? ''" />
          </template>
          <label>每期金额{{ currency ? `（${currency}）` : '' }}
            <input :value="amount" type="number" step="0.01" min="0.01" max="999999999999.99"
              inputmode="decimal" required @input="amount = ($event.target as HTMLInputElement).value" />
          </label>
          <label>周期
            <select v-model="frequency">
              <option value="daily">每日</option><option value="weekly">每周</option>
              <option value="biweekly">双周</option><option value="monthly">每月</option>
            </select>
          </label>
          <template v-if="frequency !== 'daily'">
            <label>扣款日
              <select v-if="frequency === 'monthly'" v-model="monthDay">
                <option v-for="n in 28" :key="n" :value="n">{{ n }} 日</option>
              </select>
              <select v-else v-model="weekDay">
                <option v-for="(day, i) in weekdays" :key="day" :value="i + 1">周{{ day }}</option>
              </select>
            </label>
            <label>遇非交易日
              <select v-model="strategy"><option value="postpone">顺延</option><option value="skip">跳过</option></select>
            </label>
          </template>
          <label>起始日<input v-model="start" type="date" min="2000-01-01" max="9999-12-31" :disabled="!!plan" required /></label>
          <label>结束条件
            <select v-model="endType"><option value="unlimited">不限</option><option value="by_count">按次数</option><option value="by_date">到某日</option></select>
          </label>
          <label v-if="endType === 'by_count'">扣款次数
            <input :value="count" type="number" min="1" max="2147483647" step="1" required @input="count = ($event.target as HTMLInputElement).value" />
          </label>
          <label v-if="endType === 'by_date'">截止日（含当天）
            <input v-model="end" type="date" :min="start" max="9999-12-31" required />
          </label>
        </fieldset>
        <p v-if="error && !(recovery && recovered)" :role="verifiedMatch ? 'status' : 'alert'">{{ error }}</p>
        <footer>
          <button type="button" class="ghost-button" :disabled="busy" @click="close">{{ recovery || reviewEdit ? '关闭' : '取消' }}</button>
          <template v-if="recovery && recovered">
            <button type="button" class="ghost-button" :disabled="busy" @click="emit('another')">另建计划</button>
            <button type="button" class="primary-button" :disabled="busy" @click="acceptRecovered">查看已建计划</button>
          </template>
          <template v-else-if="recovery">
            <button type="button" class="ghost-button" :disabled="busy" @click="emit('another')">放弃本次并另建</button>
            <button type="button" class="primary-button" :disabled="busy" @click="retryCreate">重试本次新建</button>
          </template>
          <button v-else-if="reviewEdit && currentPlan" type="button" class="primary-button" @click="emit('saved', currentPlan.id)">查看当前计划</button>
          <button v-else-if="reviewEdit" type="button" class="primary-button" :disabled="busy" @click="checkEdit">核对当前计划</button>
          <button v-else type="submit" class="primary-button" :disabled="busy">{{ busy ? '保存中…' : '保存' }}</button>
        </footer>
      </form>
    </dialog>
  </Teleport>
</template>

<style scoped>
dialog { width: min(440px, calc(100% - 24px)); max-height: 90dvh; padding: 0; border: 0; border-radius: 14px; color: var(--text); background: var(--surface); }
dialog::backdrop { background: #0005; }
form { padding: 20px; }
h2 { margin: 0 0 16px; font-size: 20px; color: var(--text-strong); }
fieldset { display: grid; gap: 10px; min-width: 0; margin: 0; padding: 0; border: 0; }
fieldset :deep(label) { display: grid; gap: 4px; font-size: 14px; }
fieldset :deep(input), fieldset :deep(select) { width: 100%; min-width: 0; box-sizing: border-box; border: 1px solid var(--border); border-radius: 8px; background: var(--surface-muted); color: var(--text-strong); padding: 8px 10px; font: inherit; }
fieldset :deep(:disabled) { color: var(--text-muted); }
footer { display: flex; flex-wrap: wrap; justify-content: end; gap: 8px; padding-top: 14px; }
p[role=alert] { color: var(--error); font-size: 14px; }
.recovery-note { color: var(--text-muted); font-size: 14px; }
@media (max-width: 640px) {
  dialog { width: 100%; max-width: 100%; height: 100dvh; max-height: 100dvh; border-radius: 0; }
  form {
    min-height: 100%;
    display: flex;
    flex-direction: column;
    padding: calc(20px + var(--safe-top)) calc(20px + var(--safe-right)) 20px calc(20px + var(--safe-left));
  }
  footer { position: sticky; bottom: 0; margin-top: auto; padding-bottom: var(--safe-bottom); background: var(--surface); }
}
</style>
