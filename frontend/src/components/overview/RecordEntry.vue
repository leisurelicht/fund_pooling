<script setup lang="ts">
import { ref, computed, reactive, watch } from 'vue'
import HoldingActionForm from './HoldingActionForm.vue'
import AssetSearchSelect from '@/components/shared/AssetSearchSelect.vue'
import ChannelDropdown from '@/components/shared/ChannelDropdown.vue'
import SIPPlanSelect from '@/components/sips/SIPPlanSelect.vue'
import type { Asset, TransactionType, Venue } from '@/types/portfolio'

// ---------------------------------------------------------------------------
// 状态
// ---------------------------------------------------------------------------

const emit = defineEmits<{ saved: [] }>()
const busy = ref(false)
const open = ref(false)
const selectedType = ref<TransactionType | ''>('')

const buy = reactive({
  asset: null as Asset | null,
  channel_id: null as number | null,
  venue: 'otc' as Venue,
  sip_plan_id: null as number | null,
})

watch(selectedType, () => {
  Object.assign(buy, { asset: null, channel_id: null, venue: 'otc', sip_plan_id: null })
})
watch(() => [buy.asset?.code, buy.channel_id, buy.venue], () => {
  buy.sip_plan_id = null
}, { flush: 'sync' })

function pickBuyAsset(asset: Asset) {
  buy.asset = asset
  if (!asset.is_listed) buy.venue = 'otc'
}

// ---------------------------------------------------------------------------
// 类型选项
// ---------------------------------------------------------------------------

interface TypeOption {
  value: TransactionType
  label: string
}

const typeOptions: TypeOption[] = [
  { value: 'buy', label: '买入' },
  { value: 'sell', label: '卖出' },
  { value: 'cash_dividend', label: '现金分红' },
  { value: 'reinvest_dividend', label: '红利再投' },
  { value: 'share_adjustment', label: '份额调整' },
  { value: 'opening_balance', label: '建仓' },
]

// ---------------------------------------------------------------------------
// 表单骨架：根据类型展示不同字段（具体逻辑在 04-transactions 补全）
// ---------------------------------------------------------------------------

interface FieldSet {
  showAsset: boolean
  showChannel: boolean
  showVenue: boolean
  showAmount: boolean
  showShares: boolean
  showNav: boolean
  showFee: boolean
  showFxRate: boolean
  showRealizedGain: boolean
}

const fieldSet = computed<FieldSet>(() => {
  const t = selectedType.value
  const base: FieldSet = {
    showAsset: true,
    showChannel: true,
    showVenue: false,
    showAmount: false,
    showShares: false,
    showNav: false,
    showFee: false,
    showFxRate: false,
    showRealizedGain: false,
  }
  switch (t) {
    case 'buy':
    case 'sell':
      return { ...base, showVenue: true, showAmount: true, showShares: true, showNav: true, showFee: true, showFxRate: true }
    case 'opening_balance':
      return { ...base, showVenue: true, showAmount: true, showShares: true, showRealizedGain: true }
    default:
      return base
  }
})

const actionType = computed(() => {
  const t = selectedType.value
  return t === 'cash_dividend' || t === 'reinvest_dividend' || t === 'share_adjustment' ? t : null
})

function saved() {
  busy.value = false
  close()
  emit('saved')
}

const hasType = computed(() => selectedType.value !== '')

// ---------------------------------------------------------------------------
// 关闭 & 重置
// ---------------------------------------------------------------------------

function close(): void {
  if (busy.value) return
  open.value = false
  selectedType.value = ''
}

function onBackdropClick(e: MouseEvent): void {
  if ((e.target as HTMLElement).dataset.backdrop === 'true') {
    close()
  }
}
</script>

<template>
  <!-- ================================================================ -->
  <!-- FAB 按钮：右下角固定，始终可见                                   -->
  <!-- ================================================================ -->
  <Teleport to="body">
    <button
      class="re__fab"
      type="button"
      aria-label="记一笔"
      title="记一笔"
      @click="open = true"
    >
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" aria-hidden="true">
        <path d="M12 5v14M5 12h14" />
      </svg>
    </button>
  </Teleport>

  <!-- ================================================================ -->
  <!-- 浮层面板                                                         -->
  <!-- ================================================================ -->
  <Teleport to="body">
    <div
      v-if="open"
      class="re__backdrop"
      data-backdrop="true"
      @click="onBackdropClick"
    >
      <div class="re__panel" role="dialog" aria-label="记一笔">
        <!-- 头部 -->
        <div class="re__header">
          <span class="re__title">记一笔</span>
          <button class="re__close" type="button" aria-label="关闭" @click="close">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </button>
        </div>

        <!-- 表单区域 -->
        <div class="re__body">
          <!-- 类型下拉 -->
          <div class="re__field">
            <label class="re__label" for="re-type">交易类型</label>
            <select
              id="re-type"
              v-model="selectedType"
              :disabled="busy"
              class="re__select"
            >
              <option value="" disabled>选择交易类型</option>
              <option v-for="opt in typeOptions" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </option>
            </select>
          </div>

          <!-- 骨架字段：占位显示，不实现提交逻辑 -->
          <HoldingActionForm v-if="actionType" :key="actionType" :kind="actionType" @cancel="close" @saved="saved" @busy="busy = $event" />
          <template v-else-if="hasType">
            <div v-if="fieldSet.showAsset" class="re__field">
              <label class="re__label" for="re-asset">资产</label>
              <AssetSearchSelect v-if="selectedType === 'buy'" input-id="re-asset" @select="pickBuyAsset" @clear="buy.asset = null" />
              <input v-else id="re-asset" class="re__input" type="text" placeholder="搜索资产代码或名称…" disabled readonly />
            </div>

            <div v-if="fieldSet.showChannel" class="re__field">
              <label class="re__label" for="re-channel">渠道</label>
              <ChannelDropdown v-if="selectedType === 'buy'" v-model="buy.channel_id" input-id="re-channel" include-archived />
              <input v-else id="re-channel" class="re__input" type="text" placeholder="选择渠道…" disabled readonly />
            </div>

            <div v-if="fieldSet.showVenue" class="re__field">
              <label class="re__label">场所</label>
              <div class="re__row">
                <label class="re__radio">
                  <input type="radio" name="venue" value="otc" :disabled="selectedType !== 'buy'"
                    :checked="selectedType === 'buy' && buy.venue === 'otc'" @change="buy.venue = 'otc'" />
                  场外
                </label>
                <label class="re__radio">
                  <input type="radio" name="venue" value="exchange" :disabled="selectedType !== 'buy' || !buy.asset?.is_listed"
                    :checked="selectedType === 'buy' && buy.venue === 'exchange'" @change="buy.venue = 'exchange'" />
                  场内
                </label>
              </div>
            </div>

            <SIPPlanSelect
              v-if="selectedType === 'buy' && buy.venue === 'otc' && buy.asset && buy.channel_id !== null"
              :key="`${buy.asset.code}-${buy.channel_id}`"
              v-model="buy.sip_plan_id"
              :asset-code="buy.asset.code"
              :channel-id="buy.channel_id"
            />

            <div v-if="fieldSet.showAmount" class="re__field">
              <label class="re__label">金额 ({{ selectedType === 'buy' && buy.asset ? buy.asset.currency : 'CNY' }})</label>
              <input class="re__input" type="text" placeholder="0.00" disabled readonly />
            </div>

            <div v-if="fieldSet.showShares" class="re__field">
              <label class="re__label">份额</label>
              <input class="re__input" type="text" placeholder="0.0000" disabled readonly />
            </div>

            <div v-if="fieldSet.showNav" class="re__field">
              <label class="re__label">净值 / 价格</label>
              <input class="re__input" type="text" placeholder="0.0000" disabled readonly />
            </div>

            <div v-if="fieldSet.showFee" class="re__field">
              <label class="re__label">手续费</label>
              <input class="re__input" type="text" placeholder="0.00" disabled readonly />
            </div>

            <div v-if="fieldSet.showFxRate" class="re__field">
              <label class="re__label">汇率</label>
              <input class="re__input" type="text" placeholder="1.000000" disabled readonly />
            </div>

            <div v-if="fieldSet.showRealizedGain" class="re__field">
              <label class="re__label">已实现收益 (CNY)</label>
              <input class="re__input" type="text" placeholder="0.00" disabled readonly />
            </div>

            <!-- 备注（所有类型共享） -->
            <div class="re__field">
              <label class="re__label">备注</label>
              <textarea class="re__textarea" placeholder="选填" disabled readonly />
            </div>
          </template>
        </div>

        <!-- 底部按钮 -->
        <div v-if="!actionType" class="re__footer">
          <button class="re__btn re__btn--cancel" type="button" @click="close">
            取消
          </button>
          <button class="re__btn re__btn--submit" type="button" disabled>
            提交
          </button>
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

  .re__fab {
    right: 16px;
    bottom: 76px; /* 避开移动端底部导航 */
    width: 48px;
    height: 48px;
  }
}
</style>