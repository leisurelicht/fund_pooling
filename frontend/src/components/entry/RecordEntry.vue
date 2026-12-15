<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { originalMoney } from '@/utils/numberDisplay'
import AssetSearchSelect from '@/components/shared/AssetSearchSelect.vue'
import ChannelDropdown from '@/components/shared/ChannelDropdown.vue'
import SIPPlanSelect from '@/components/sips/SIPPlanSelect.vue'
import { session } from '@/auth/session'
import type { User } from '@/api/auth'
import { useRecordEntry } from '@/composables/useRecordEntry'
import { ledgerReceipt as receipt, publishLedgerReceipt } from '@/stores/ledger'
import type { Transaction } from '@/types/portfolio'
import HoldingActionForm from './HoldingActionForm.vue'
import EntryRetry from './EntryRetry.vue'

const statusLabel = { pending: '待确认', confirmed: '已确认', failed: '失败', voided: '已作废' }
const { show, open, type, form, requestId, today, busy, error, pending, save, retry, available, channelRestriction, loadingHoldings,
  holdingsError, ratesError, retryHoldings, retryRate, editRate, currency, isOpening, otcBuy, otcSell, preview, submit, reset } = useRecordEntry(saved)
const actionType = computed(() => {
  const value = type.value
  return value === 'cash_dividend' || value === 'reinvest_dividend' || value === 'share_adjustment' ? value : null
})

const route = useRoute()
const router = useRouter()
function selectType(event: Event) {
  const kind = (event.target as HTMLSelectElement).value
  if (kind === 'transfer') {
    reset()
    const query = route.name === 'transactions' ? route.query : {}
    void router.push({ name: 'transactions', query: { ...query, form: 'transfer' } })
  } else {
    type.value = kind as typeof type.value
  }
}

let ownerAtOpen: User | null = null
function openEntry() {
  if (show.value) return
  ownerAtOpen = session.user
  receipt.value = null
  open()
}
defineExpose({ openEntry })

function saved(row: Transaction) {
  reset()
  publishLedgerReceipt(ownerAtOpen, row)
}
</script>

<template>
  <Teleport to="body">
    <button class="re__fab" type="button" aria-label="记一笔" title="记一笔" @click="openEntry">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" aria-hidden="true">
        <path d="M12 5v14M5 12h14" />
      </svg>
    </button>
    <div v-if="receipt" class="re__receipt" role="status">
      <template v-if="'deleted' in receipt">已删除流水 #{{ receipt.id }}</template>
      <template v-else>已保存流水 #{{ receipt.id }} · {{ statusLabel[receipt.status] }}</template>
      <p v-if="!('deleted' in receipt) && receipt.type === 'transfer_out' && receipt.status === 'confirmed' && receipt.amount != null">已保存成对转移，录入结转成本 {{ originalMoney(receipt.amount, receipt.currency) }}。</p>
      <template v-if="receipt.recalculate_ranges?.length">
        <p>交易日 {{ receipt.trade_date }}。受影响的已有快照从 {{ receipt.recalculate_ranges[0]?.from_date }} 至 {{ receipt.recalculate_ranges.at(-1)?.to_date }}。</p>
        <p v-if="receipt.recalculate_ranges.length > 1">请按日期顺序分批核对，每次最多 365 天。</p>
        <div v-for="range in receipt.recalculate_ranges" :key="range.from_date">
          <RouterLink :to="{ name: 'settings', query: { ...range } }"
            @click="receipt?.recalculate_ranges?.length === 1 && (receipt = null)">
            {{ receipt.recalculate_ranges.length === 1 ? '重算快照' : `重算 ${range.from_date} 至 ${range.to_date}` }}
          </RouterLink>
        </div>
      </template>
      <button type="button" @click="receipt = null">{{ receipt.recalculate_ranges?.length ? '暂不重算' : '关闭' }}</button>
    </div>
    <div v-if="show" class="re__backdrop" @click.self="reset" @keydown.esc="reset">
      <div class="re__panel" role="dialog" aria-modal="true" aria-label="记一笔">
        <div class="re__header">
          <span class="re__title">记一笔</span>
          <button class="re__close" type="button" aria-label="关闭" :disabled="busy" @click="reset">×</button>
        </div>
        <div class="re__body">
          <div class="re__field">
            <label for="re-type">交易类型</label>
            <select id="re-type" :value="type" @change="selectType" class="re__select" :disabled="busy || !!pending">
              <option value="" disabled>选择交易类型</option>
              <option value="buy">买入</option><option value="sell">卖出</option>
              <option value="cash_dividend">现金分红</option><option value="reinvest_dividend">红利再投</option>
              <option value="share_adjustment">份额调整</option><option value="opening_balance">初始持仓（建仓）</option>
              <option value="transfer">转移</option>
            </select>
          </div>
          <HoldingActionForm v-if="actionType" :key="actionType" :kind="actionType" :request-id="requestId"
            :busy="busy" :pending="!!pending" :error="error" @cancel="reset" @save="save" />
          <form v-else-if="type" :key="type" @submit.prevent="submit">
            <fieldset class="re__form" :disabled="busy || !!pending">
              <div class="re__field">
                <label for="re-asset">资产</label>
                <AssetSearchSelect input-id="re-asset" @select="form.asset = $event" @clear="form.asset = null" />
              </div>
              <div class="re__row">
                <label class="re__radio"><input v-model="form.venue" type="radio" value="otc" />场外</label>
                <label class="re__radio"><input v-model="form.venue" type="radio" value="exchange" :disabled="!form.asset?.is_listed" />场内</label>
              </div>
              <div class="re__field">
                <label for="re-channel">渠道</label>
                <ChannelDropdown :key="String(form.archivedDeduction)" :model-value="form.channel?.id"
                  @select="form.channel = $event" input-id="re-channel" :archived-only="form.archivedDeduction" />
                <label v-if="otcBuy" class="re__radio">
                  <input v-model="form.archivedDeduction" type="checkbox" />补记已归档渠道的定投实扣
                </label>
              </div>
              <label>{{ otcBuy ? '实际扣款日' : otcSell ? '申请日期' : '交易日期' }}
                <input v-model="form.trade_date" class="re__input" type="date" :max="today" required />
              </label>
              <SIPPlanSelect v-if="otcBuy && form.asset && form.channel?.id" :key="`${form.asset.code}-${form.channel?.id}`"
                v-model="form.sip_plan_id" :asset-code="form.asset.code" :channel-id="form.channel?.id"
                :required="form.archivedDeduction" />
              <label>{{ isOpening ? '累计成本' : otcBuy ? '实付金额（含申购费）' : type === 'buy' ? '实付金额（含手续费）' : '成交毛额' }}（{{ currency || '原币' }}）
                <input v-model="form.amount" class="re__input" inputmode="decimal" pattern="[0-9]+(\.[0-9]{1,2})?"
                  :required="isOpening || otcBuy || (form.venue === 'exchange' && !form.shares)" />
              </label>
              <label>{{ otcSell ? '申请份额' : isOpening ? '持有份额' : '成交份额' }}
                <input v-model="form.shares" class="re__input" inputmode="decimal" pattern="[0-9]+(\.[0-9]{1,4})?"
                  :required="isOpening || otcSell || (form.venue === 'exchange' && !form.amount)" />
              </label>
              <p v-if="type === 'sell' && form.asset && form.channel?.id" role="status">
                {{ loadingHoldings ? '正在读取可用份额…' : holdingsError || '当日可用份额 ' + available }}
                <button v-if="holdingsError" type="button" @click="retryHoldings++">重试</button>
              </p>
              <template v-if="!isOpening">
                <label>{{ form.venue === 'exchange' ? '成交价' : '成交净值（可待确认）' }}
                  <input v-model="form.nav" class="re__input" inputmode="decimal" pattern="[0-9]+(\.[0-9]{1,4})?" :required="form.venue === 'exchange'" />
                </label>
                <label>{{ otcBuy ? '其中申购费' : otcSell ? '赎回费（未提供可留空）' : '手续费' }}
                  <input v-model="form.fee" class="re__input" inputmode="decimal" pattern="[0-9]+(\.[0-9]{1,2})?" />
                </label>
                <p v-if="preview">{{ preview }}{{ otcBuy ? '，确认时以平台实际份额为准。' : '' }}</p>
              </template>
              <template v-if="otcBuy || otcSell">
                <label>平台有效申请日（选填）<input v-model="form.effective_application_date" class="re__input" type="date" /></label>
                <label>实际提交时间（北京时间，选填）<input v-model="form.submitted_at" class="re__input" type="datetime-local" /></label>
              </template>
              <label v-if="currency && currency !== 'CNY'">成交汇率（每 1 {{ currency }} 折合人民币）
                <input  :value="form.fx_rate" @input="editRate(($event.target as HTMLInputElement).value)" class="re__input" inputmode="decimal" pattern="[0-9]+(\.[0-9]{1,6})?" required />
              </label>
              <p v-if="ratesError" role="alert">{{ ratesError }} <button type="button" @click="retryRate++">重试</button></p>
              <label v-if="isOpening">历史已实现收益（CNY，选填）
                <input v-model="form.realized_gain" class="re__input" inputmode="text" pattern="-?[0-9]+(\.[0-9]{1,2})?" />
              </label>
              <label>备注<textarea v-model="form.notes" class="re__textarea" rows="2" /></label>
              <p v-if="!form.asset || !form.channel?.id" role="status">
                {{ !form.asset ? '请搜索并选用资产，未匹配时可新建资产。' : '请选择记账渠道。' }}
              </p>
              <p v-if="channelRestriction" role="status">{{ channelRestriction }}</p>
              <p v-if="error" role="alert">{{ error }}</p>
              <div v-if="!pending" class="re__footer">
                <button class="re__btn re__btn--cancel" type="button" @click="reset">取消</button>
                <button class="re__btn re__btn--submit" type="submit" :disabled="busy || !form.asset || !form.channel || !!channelRestriction">{{ busy ? '保存中…' : '提交' }}</button>
              </div>
            </fieldset>
          </form>
          <EntryRetry v-if="pending" :entry="pending" :busy="busy" @retry="retry" @close="reset" />
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
/* ------------------------------------------------------------------ */
/* FAB                                                                */
/* ------------------------------------------------------------------ */

.re__fab {
  position: fixed;
  right: 28px;
  bottom: 32px;
  z-index: 200;
  display: grid;
  place-items: center;
  width: 52px;
  height: 52px;
  border: none;
  border-radius: 50%;
  background: var(--accent);
  color: #fff;
  box-shadow: 0 4px 14px rgba(37, 99, 235, 0.35);
  cursor: pointer;
  transition: transform 0.15s ease, box-shadow 0.15s ease;
}

.re__fab:hover {
  transform: scale(1.06);
  box-shadow: 0 6px 20px rgba(37, 99, 235, 0.45);
}

.re__fab svg {
  width: 24px;
  height: 24px;
}

/* ------------------------------------------------------------------ */
/* 遮罩                                                               */
/* ------------------------------------------------------------------ */

.re__backdrop {
  position: fixed;
  inset: 0;
  z-index: 400;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(0, 0, 0, 0.35);
  padding: 24px;
}

/* ------------------------------------------------------------------ */
/* 面板                                                               */
/* ------------------------------------------------------------------ */

.re__panel {
  width: 100%;
  max-width: 420px;
  max-height: calc(100vh - 48px);
  display: flex;
  flex-direction: column;
  background: var(--surface);
  border-radius: 14px;
  box-shadow: var(--shadow);
  overflow: hidden;
}

/* ------------------------------------------------------------------ */
/* 头部                                                               */
/* ------------------------------------------------------------------ */

.re__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 20px;
  border-bottom: 1px solid var(--border);
}

.re__title {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-strong);
}

.re__close {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
}

.re__close:hover {
  background: var(--surface-muted);
  color: var(--text);
}

.re__close svg {
  width: 16px;
  height: 16px;
}

/* ------------------------------------------------------------------ */
/* 表单区域                                                           */
/* ------------------------------------------------------------------ */

.re__body {
  flex: 1;
  overflow-y: auto;
  padding: 20px 20px 8px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.re__field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.re__label {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-muted);
}

.re__select,
.re__input {
  width: 100%;
  padding: 8px 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  font-size: 14px;
  color: var(--text-strong);
  background: var(--surface);
  outline: none;
  transition: border-color 0.15s ease;
}

.re__select:focus,
.re__input:focus {
  border-color: var(--accent);
}

.re__select:disabled,
.re__input:disabled,
.re__textarea:disabled {
  opacity: 0.5;
  background: var(--surface-muted);
  cursor: not-allowed;
}

.re__select {
  cursor: pointer;
  appearance: none;
  background-image: url("data:image/svg+xml,%3Csvg viewBox='0 0 24 24' fill='none' stroke='%2364748b' stroke-width='2' stroke-linecap='round' xmlns='http://www.w3.org/2000/svg'%3E%3Cpath d='M6 9l6 6 6-6'/%3E%3C/svg%3E");
  background-repeat: no-repeat;
  background-position: right 10px center;
  background-size: 16px;
  padding-right: 32px;
}

.re__row {
  display: flex;
  gap: 16px;
}

.re__radio {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 14px;
  color: var(--text);
  cursor: pointer;
}

.re__radio:has(input:disabled) { opacity: 0.5; }

.re__textarea {
  width: 100%;
  padding: 8px 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  font-size: 14px;
  color: var(--text-strong);
  background: var(--surface);
  outline: none;
  resize: vertical;
  min-height: 64px;
  font-family: inherit;
  transition: border-color 0.15s ease;
}

.re__textarea:focus {
  border-color: var(--accent);
}

/* ------------------------------------------------------------------ */
/* 底部按钮                                                           */
/* ------------------------------------------------------------------ */

.re__footer {
  display: flex;
  gap: 10px;
  padding: 14px 20px;
  border-top: 1px solid var(--border);
}

.re__btn {
  flex: 1;
  padding: 10px 0;
  border-radius: 8px;
  font-size: 14px;
  font-weight: 500;
  cursor: pointer;
  transition: background 0.15s ease;
}

.re__btn--cancel {
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--text);
}

.re__btn--cancel:hover {
  background: var(--surface-muted);
}

.re__btn--submit {
  border: none;
  background: var(--accent);
  color: #fff;
}

.re__btn--submit:hover:not(:disabled) {
  opacity: 0.9;
}

.re__btn--submit:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

/* ------------------------------------------------------------------ */
/* 响应式                                                             */
/* ------------------------------------------------------------------ */

@media (max-width: 640px) {
  .re__backdrop {
    padding: 0;
    align-items: flex-end;
  }

  .re__panel {
    max-width: none;
    max-height: 85vh;
    border-radius: 16px 16px 0 0;
  }
}

@media (max-width: 768px) {
  .re__fab {
    right: 16px;
    bottom: var(--entry-bottom);
    width: var(--entry-size);
    height: var(--entry-size);
  }
}

.re__form { display: grid; gap: 14px; padding: 0 0 14px; border: 0; margin: 0; min-width: 0; }
.re__form label:not(.re__radio), .re__field { display: grid; gap: 6px; font-size: 13px; color: var(--text-muted); }
.re__body { padding-bottom: 16px; }
.re__body p { margin: 0; font-size: 13px; }
.re__body [role=alert] { color: var(--error); }
.re__footer { padding: 12px 0 0; }
.re__receipt { position: fixed; z-index: 201; bottom: 96px; right: 20px; max-width: min(92vw, 400px); padding: 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--surface); box-shadow: var(--shadow); }
.re__receipt button { margin-left: 8px; }
@media (max-width: 768px) { .re__receipt { bottom: var(--mobile-footer-space); } }
</style>
