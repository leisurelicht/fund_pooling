<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useSummary } from '@/composables/useSummary'
import { useMobile } from '@/composables/useMobile'
import { annualizedPercent, money } from '@/utils/numberDisplay'

const router = useRouter()
const { summary, loading, error, refresh } = useSummary()
defineExpose({ refresh, loading })
const mobile = useMobile()
const showMore = defineModel<boolean>('showMore', { default: false })
const extraId = useId()
const collapsed = computed(() => mobile.value && !showMore.value)
const showReturnBasis = defineModel<boolean>('showReturnBasis', { default: false })
const returnBasisId = useId()

/** 上次成功刷新的时刻，用于展示「上次刷新 HH:MM」。 */
const lastRefresh = ref<Date | null>(null)

watch(summary, (val) => {
  if (val !== null) lastRefresh.value = new Date()
})

// ---------------------------------------------------------------------------
// 格式化工具
// ---------------------------------------------------------------------------

/** 金额和涨跌率各按两位小数显示。归零后符号与颜色同为中性，其他值保留原始十进制精度。 */
function displayedDecimal(val: string): string {
  return Math.abs(Number(val)) < 0.005 ? '0' : val
}

function fmtMoney(val: string | null | undefined, signed = false): string {
  if (!val || !Number.isFinite(Number(val))) return '--'
  const value = displayedDecimal(val)
  return (signed && Number(value) > 0 ? '+' : '') + money(value)
}

function fmtPct(val: string): string {
  const value = displayedDecimal(val)
  return (Number(value) > 0 ? '+' : '') + annualizedPercent(value)
}

/** 判断涨跌颜色：正 → var(--up)，负 → var(--down)。 */
function gainColorClass(val: string | null | undefined): string {
  if (val == null || val === '') return ''
  const num = Number(displayedDecimal(val))
  if (Number.isNaN(num)) return ''
  if (num > 0) return 'strip__gain--up'
  if (num < 0) return 'strip__gain--down'
  return ''
}

/** 服务端返回的是自然日，不随浏览器时区偏移。 */
function fmtDate(val: string | null | undefined): string {
  if (val == null || val === '') return '--'
  const d = new Date(val)
  if (Number.isNaN(d.getTime())) return '--'
  if (mobile.value) return d.toISOString().slice(5, 10)
  return `${d.getUTCMonth() + 1}月${d.getUTCDate()}日`
}

/** Date → HH:MM。 */
function fmtTime(d: Date): string {
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  return `${hh}:${mm}`
}

// ---------------------------------------------------------------------------
// 派生数据
// ---------------------------------------------------------------------------

/** 六个指标项的配置，value 从 summary 上取值。 */
interface MetricDef {
  label: string
  value: string
  size?: 'lg'
  valueColor?: string
  pct?: string
  pctColor?: string
  explainRate?: boolean
  hint?: string | null
}

const metrics = computed<MetricDef[]>(() => {
  const s = summary.value
  const valuationIncomplete = (s?.price_missing ?? 0) > 0 || (s?.fx_missing ?? 0) > 0
  return [
    {
      label: '总资产',
      value: fmtMoney(s?.total_market_value),
      size: 'lg',
      hint: valuationIncomplete ? '仅计入可估值的持仓' : null,
    },
    {
      label: '今日涨跌',
      value: fmtMoney(s?.daily_gain, true),
      valueColor: gainColorClass(s?.daily_gain),
      pct: s?.daily_gain != null && s.daily_gain_pct != null ? fmtPct(s.daily_gain_pct) : undefined,
      pctColor: gainColorClass(s?.daily_gain_pct),
      hint: s?.daily_gain == null ? s?.daily_gain_reason : null,
    },
    {
      label: '累计收益',
      value: fmtMoney(s?.total_gain, true),
      valueColor: gainColorClass(s?.total_gain),
      pct: s?.total_gain_pct != null ? fmtPct(s.total_gain_pct) : undefined,
      pctColor: gainColorClass(s?.total_gain_pct),
      explainRate: true,
    },
    {
      label: '剩余持仓成本',
      value: fmtMoney(s?.cost_basis),
      hint: valuationIncomplete ? '含暂时无法估值的持仓' : null,
    },
    { label: '在途资金', value: fmtMoney(s?.in_transit) },
    { label: '持仓天数', value: s?.holding_days != null ? `${s.holding_days} 天` : '--' },
  ]
})

const groups = computed(() => [metrics.value.slice(0, 3), metrics.value.slice(3)])

/** 价格 / 汇率更新时间文本。 */
const priceAsOf = computed(() => fmtDate(summary.value?.price_as_of))
const fxAsOf = computed(() => fmtDate(summary.value?.fx_as_of))

/** 是否有汇率缺失需要提示。 */
const hasFxMissing = computed(() => (summary.value?.fx_missing ?? 0) > 0)

/** 底部刷新时间文本。 */
const refreshLabel = computed(() => {
  if (lastRefresh.value) return `上次刷新 ${fmtTime(lastRefresh.value)}`
  return ''
})

function goSettings(): void {
  router.push({ name: 'settings' })
}
</script>

<template>
  <div class="strip">
    <div class="strip__card">
      <template v-for="(group, index) in groups" :key="index">
        <button
          v-if="index === 1 && mobile"
          type="button"
          class="strip__more"
          :aria-expanded="showMore"
          :aria-controls="extraId"
          @click="showMore = !showMore"
        >
          {{ showMore ? '收起' : '更多' }}
          <span aria-hidden="true">{{ showMore ? '▲' : '▼' }}</span>
        </button>
        <div
          :id="index === 1 ? extraId : undefined"
          :class="index === 1 ? 'strip__extras' : 'strip__primary'"
          :aria-hidden="index === 1 ? collapsed : undefined"
        >
          <div class="strip__metrics">
            <div
              v-for="m in group"
              :key="m.label"
              class="strip__metric"
              :class="{ 'strip__metric--lg': m.size === 'lg' }"
            >
              <template v-if="loading && !summary">
                <span class="strip__label strip__label--skeleton" />
                <span class="strip__figures">
                  <span class="strip__value strip__value--skeleton" />
                </span>
              </template>
              <template v-else>
                <span class="strip__label">{{ m.label }}</span>
                <div class="strip__figures">
                  <button
                    v-if="m.explainRate && m.pct"
                    type="button"
                    class="strip__rate-toggle"
                    :aria-controls="returnBasisId"
                    :aria-expanded="showReturnBasis"
                    @click="showReturnBasis = !showReturnBasis"
                  >
                    <span>收益率</span>
                    <span class="strip__rate-number">
                      <span class="strip__pct" :class="m.pctColor">{{ m.pct }}</span>
                      <span class="strip__chevron" aria-hidden="true" />
                    </span>
                  </button>
                  <span v-else-if="m.pct" class="strip__pct" :class="m.pctColor">{{ m.pct }}</span>
                  <span class="strip__value" :class="m.valueColor">
                    <span v-for="(part, i) in m.value.match(/[^,]+,?/g)" :key="i" class="strip__part">{{ part }}</span>
                  </span>
                  <span v-if="m.hint" class="strip__hint">{{ m.hint }}</span>
                </div>
              </template>
            </div>
          </div>
        </div>
      </template>
      <!-- 原生 hidden 随正文同步更新，使慢到的指标说明在恢复滚动前就占据正确高度。 -->
      <p
        :hidden="!showReturnBasis || summary?.total_gain_pct == null"
        :id="returnBasisId"
        class="strip__basis"
      >
        累计收益包含建账前已实现的收益。计算收益率时，先扣除这部分收益，再除以累计投入成本。
      </p>
    </div>

    <!-- 数据新鲜度 -->
    <div class="strip__footer">
      <span v-if="priceAsOf !== '--'">价格更新至 {{ priceAsOf }}</span>
      <template v-if="priceAsOf !== '--' && fxAsOf !== '--'">
        <span class="strip__dot" aria-hidden="true">·</span>
      </template>
      <span v-if="fxAsOf !== '--'">汇率更新至 {{ fxAsOf }}</span>
      <template v-if="(priceAsOf !== '--' || fxAsOf !== '--') && refreshLabel">
        <span class="strip__dot" aria-hidden="true">·</span>
      </template>
      <span v-if="refreshLabel">{{ refreshLabel }}</span>
    </div>

    <!-- 汇率缺失提示 -->
    <div v-if="hasFxMissing" class="strip__warning" role="alert">
      <span>{{ summary?.fx_missing }} 个外币持仓缺少汇率数据，可能影响市值计算。</span>
      <button class="strip__warning-link" type="button" @click="goSettings">
        前往设置 →
      </button>
    </div>

    <!-- 请求失败提示 -->
    <div v-if="error" class="strip__error" role="alert">
      <span>{{ summary ? '总览刷新失败，仍显示上次数据。' : '' }}{{ error }}</span>
      <button class="strip__error-link" type="button" @click="refresh()">
        重试
      </button>
    </div>
  </div>
</template>

<style scoped>
/* ------------------------------------------------------------------ */
/* 容器 */
/* ------------------------------------------------------------------ */

.strip {
  margin-bottom: 20px;
}

/* ------------------------------------------------------------------ */
/* 六格卡片 */
/* ------------------------------------------------------------------ */

.strip__card {
  border: 1px solid var(--border);
  border-radius: 18px;
  box-shadow: var(--shadow);
  overflow: hidden;
  background: var(--border);
}

.strip__metrics {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 1px;
}

.strip__extras, .strip__basis {
  border-top: 1px solid var(--border);
}

.strip__metric {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 22px 24px;
  background: var(--surface);
  min-height: 132px;
  /* 防止数值把 grid 轨道撑宽，导致整列被 .strip__card 的 overflow:hidden 裁掉 */
  min-width: 0;
}

.strip__label {
  align-self: flex-start;
  font-size: 13px;
  font-weight: 500;
  color: var(--text-muted);
  line-height: 1.2;
}

/* 百分比在上，金额靠底对齐，缺数原因仍显示在金额下方。 */
.strip__figures {
  display: flex;
  flex-direction: column;
  margin-top: auto;
  align-items: flex-end;
  text-align: right;
  gap: 2px;
  width: 100%;
  color: var(--text-strong);
}

.strip__pct {
  max-width: 100%;
  line-break: anywhere;
  text-wrap: balance;
  font-size: 12px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  line-height: 1.4;
}

.strip__figures > .strip__pct {
  line-height: 24px;
}

.strip__rate-toggle {
  display: inline-flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  align-items: center;
  gap: 5px;
  min-height: 24px;
  padding: 0 4px;
  margin-right: -4px;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--text-muted);
  font: inherit;
  font-size: 12px;
  max-width: 100%;
  cursor: pointer;
}

.strip__rate-number {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.strip__rate-toggle:hover,
.strip__rate-toggle[aria-expanded="true"] {
  background: var(--surface-muted);
}

.strip__rate-toggle:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.strip__chevron {
  flex-shrink: 0;
  width: 5px;
  height: 5px;
  border: solid currentColor;
  border-width: 0 1px 1px 0;
  transform: translateY(-1px) rotate(45deg);
}

.strip__rate-toggle[aria-expanded="true"] .strip__chevron {
  transform: translateY(1px) rotate(225deg);
}

.strip__basis {
  grid-column: 1 / -1;
  margin: 0;
  padding: 10px 20px;
  background: var(--surface-muted);
  color: var(--text-muted);
  font-size: 12px;
  line-height: 1.6;
}

/* 数值为 -- 时的原因说明：灰色小字，不继承涨跌色 */
.strip__hint {
  margin-top: 2px;
  font-size: 11.5px;
  font-weight: 400;
  line-height: 1.3;
  color: var(--text-muted);
  white-space: normal;
  overflow-wrap: anywhere;
  max-width: 100%;
}

.strip__value {
  font-size: clamp(22px, 2.3vw, 30px);
  font-weight: 600;
  color: inherit;
  font-variant-numeric: tabular-nums;
  line-height: 1.3;
  max-width: 100%;
}

/* 极大金额按千分位换行，保留首组符号和末组小数。 */
.strip__part {
  display: inline-block;
  max-width: 100%;
  overflow-wrap: anywhere;
}

.strip__metric--lg {
  container-type: inline-size;
  background: linear-gradient(to top, #102e7799, transparent 75%),
    linear-gradient(110deg, #173f9d 4%, #2252bccc 52%, #2659c033),
    var(--landscape) right bottom / auto 100% no-repeat, #75acff;
}

.strip__metric--lg :is(.strip__figures, .strip__label, .strip__hint) {
  color: white;
  text-shadow: 0 1px 4px #14387f55;
}

.strip__extras .strip__metric {
  min-height: 0;
  gap: 6px;
  padding-block: 16px;
}

.strip__extras .strip__value {
  font-size: 19px;
}

.strip__pct {
  padding-inline: 6px;
  border-radius: 6px;
}

.strip__pct.strip__gain--up { background: var(--up-soft); }
.strip__pct.strip__gain--down { background: var(--down-soft); }

.strip__metric--lg .strip__value {
  font-size: clamp(26px, 10cqi, 40px);
  font-weight: 700;
  letter-spacing: -0.01em;
}

/* 横屏两侧的安全区可能让总资产格比普通桌面更窄。 */
@container (width < 186px) {
  .strip__metric--lg .strip__value { font-size: 30px; }
}

/* 金额和收益率的方向可能不同，分别着色。 */
.strip__gain--up {
  color: var(--up);
}

.strip__gain--down {
  color: var(--down);
}

/* ------------------------------------------------------------------ */
/* 骨架屏 */
/* ------------------------------------------------------------------ */

.strip__label--skeleton,
.strip__value--skeleton {
  display: inline-block;
  border-radius: 5px;
  background: var(--skeleton, var(--border));
  animation: strip-skeleton-pulse 1.5s ease-in-out infinite;
  color: transparent !important;
}

.strip__label--skeleton {
  align-self: flex-start;
  width: 48px;
  height: 14px;
}

.strip__value--skeleton {
  width: 120px;
  height: 26px;
}

.strip__metric--lg .strip__value--skeleton {
  width: 180px;
  height: 34px;
}

@keyframes strip-skeleton-pulse {
  0%, 100% { opacity: 1; }
  50%      { opacity: 0.4; }
}

/* ------------------------------------------------------------------ */
/* 底部信息条 */
/* ------------------------------------------------------------------ */

.strip__footer {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0;
  padding: 10px 4px 0;
  font-size: 13px;
  color: var(--text-muted);
}

.strip__dot {
  margin: 0 6px;
}

/* ------------------------------------------------------------------ */
/* 汇率缺失提示（黄条） */
/* ------------------------------------------------------------------ */

.strip__warning {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 10px;
  padding: 8px 12px;
  border-radius: 8px;
  border: 1px solid var(--warning-soft, rgba(245, 158, 11, 0.18));
  background: var(--warning-soft, rgba(245, 158, 11, 0.1));
  font-size: 14px;
  color: var(--warning, #d97706);
}

.strip__warning-link {
  flex-shrink: 0;
  padding: 0;
  border: none;
  background: transparent;
  font-size: 14px;
  font-weight: 500;
  color: inherit;
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 2px;
}

.strip__warning-link:hover {
  opacity: 0.8;
}

/* ------------------------------------------------------------------ */
/* 请求失败提示 */
/* ------------------------------------------------------------------ */

.strip__error {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 10px;
  padding: 8px 12px;
  border-radius: 8px;
  border: 1px solid var(--error-soft, rgba(239, 68, 68, 0.15));
  background: var(--error-soft, rgba(239, 68, 68, 0.08));
  font-size: 14px;
  color: var(--error, #ef4444);
}

.strip__error-link {
  flex-shrink: 0;
  padding: 0;
  border: none;
  background: transparent;
  font-size: 14px;
  font-weight: 500;
  color: inherit;
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 2px;
}

.strip__error-link:hover {
  opacity: 0.8;
}

/* ------------------------------------------------------------------ */
/* 响应式：窄屏折两行 */
/* ------------------------------------------------------------------ */

@media (min-width: 769px) and (max-width: 900px) {
  .strip__metric {
    padding-inline: 10px;
  }
}

@media (max-width: 768px) {
  .strip__primary .strip__metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .strip__metric {
    padding: 12px 14px;
    min-height: 78px;
    gap: 6px;
  }

  .strip__metric--lg {
    grid-column: 1 / -1;
    padding-block: 18px;
  }

  .strip__metric--lg .strip__figures {
    align-items: flex-start;
    text-align: left;
  }

  .strip__metric--lg .strip__value {
    font-size: 30px;
  }

  .strip__value {
    font-size: 17px;
  }

  .strip__hint {
    font-size: 11px;
  }

  .strip__more {
    display: flex;
    justify-content: center;
    align-items: center;
    gap: 6px;
    width: 100%;
    min-height: 40px;
    border: 0;
    border-top: 1px solid var(--border);
    background: var(--surface);
    color: var(--accent);
    font-size: 13px;
    cursor: pointer;
  }

  .strip__more:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: -3px;
  }

  .strip__more span {
    font-size: 9px;
  }

  .strip__extras {
    display: grid;
    grid-template-rows: 1fr;
    border: 0;
    transition: grid-template-rows 200ms ease, visibility 200ms;
  }

  .strip__extras[aria-hidden="true"] {
    grid-template-rows: 0fr;
    visibility: hidden;
  }

  .strip__extras .strip__metrics {
    min-height: 0;
    overflow: hidden;
  }

  .strip__extras .strip__metric {
    border-top: 1px solid var(--border);
    padding-inline: 8px;
  }

  .strip__extras .strip__label {
    font-size: 12px;
  }

  .strip__extras .strip__value {
    font-size: 14px;
  }

  .strip__footer {
    flex-wrap: nowrap;
    white-space: nowrap;
    overflow-x: auto;
    padding-inline: 0;
    font-size: 11px;
  }

  .strip__dot {
    margin-inline: 3px;
  }

  .strip__warning, .strip__warning-link {
    font-size: 12px;
  }

  .strip__warning span, .strip__error span {
    overflow-wrap: anywhere;
  }
}

@media (max-width: 400px) {
  .strip__metric {
    padding-inline: 10px;
  }

  .strip__value {
    font-size: 15px;
  }
}
</style>
