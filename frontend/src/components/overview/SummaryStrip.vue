<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useSummary } from '@/composables/useSummary'

const router = useRouter()
const { summary, loading, error } = useSummary()

/** 上次成功刷新的时刻，用于展示「上次刷新 HH:MM」。 */
const lastRefresh = ref<Date | null>(null)

watch(summary, (val) => {
  if (val !== null) lastRefresh.value = new Date()
})



// ---------------------------------------------------------------------------
// 格式化工具
// ---------------------------------------------------------------------------

const currencyFormatter = new Intl.NumberFormat('zh-CN', {
  style: 'currency',
  currency: 'CNY',
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
})

/** 金额字符串 → 带 ¥ 的本地化格式。 */
function fmtMoney(val: string | null | undefined): string {
  if (val == null || val === '') return '--'
  const num = Number(val)
  if (Number.isNaN(num)) return '--'
  return currencyFormatter.format(num)
}

/** 百分比字符串 → 带 ± 的两位小数。 */
function fmtPct(val: string | null | undefined): string {
  if (val == null || val === '') return '--'
  const num = Number(val)
  if (Number.isNaN(num)) return '--'
  const prefix = num > 0 ? '+' : ''
  return `${prefix}${num.toFixed(2)}%`
}

/** 金额 → 带正负号的本地化格式（用于涨跌额）。 */
function fmtSignedMoney(val: string | null | undefined): string {
  if (val == null || val === '') return '--'
  const num = Number(val)
  if (Number.isNaN(num)) return '--'
  const prefix = num > 0 ? '+' : ''
  return `${prefix}${currencyFormatter.format(num)}`
}

/** 判断涨跌颜色：正 → var(--up)，负 → var(--down)。 */
function gainColorClass(val: string | null | undefined): string {
  if (val == null || val === '') return ''
  const num = Number(val)
  if (Number.isNaN(num)) return ''
  if (num > 0) return 'strip__gain--up'
  if (num < 0) return 'strip__gain--down'
  return ''
}

/**
 * 涨跌金额 + 百分比。
 *
 * 百分比为 null 时（如 cost_basis 为 0、缺昨日快照）只显示金额，
 * 不能把 '--' 拼在金额后面，否则会出现「¥0.00 --」这种半截字符串。
 */
function fmtGainWithPct(
  amount: string | null | undefined,
  pct: string | null | undefined,
): string {
  const money = fmtSignedMoney(amount)
  if (pct == null || pct === '') return money
  return `${money} ${fmtPct(pct)}`
}

/** YYYY-MM-DD → 本地日期（如「12月11日」）。 */
function fmtDate(val: string | null | undefined): string {
  if (val == null || val === '') return '--'
  const d = new Date(val)
  if (Number.isNaN(d.getTime())) return '--'
  return `${d.getMonth() + 1}月${d.getDate()}日`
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
  value: () => string
  size: 'lg' | 'md'
  /** 可选的颜色 class。 */
  colorClass?: () => string
}

const metrics = computed<MetricDef[]>(() => {
  const s = summary.value
  if (!s) {
    return [
      { label: '总资产', value: () => '--', size: 'lg' },
      { label: '今日涨跌', value: () => '--', size: 'md' },
      { label: '累计收益', value: () => '--', size: 'md' },
      { label: '成本基础', value: () => '--', size: 'md' },
      { label: '在途资金', value: () => '--', size: 'md' },
      { label: '持仓天数', value: () => '--', size: 'md' },
    ]
  }
  return [
    { label: '总资产', value: () => fmtMoney(s.total_market_value), size: 'lg' },
    {
      label: '今日涨跌',
      value: () => {
        // 没有快照时整体无涨跌可言
        if (s.daily_gain == null) return '--'
        return fmtGainWithPct(s.daily_gain, s.daily_gain_pct)
      },
      size: 'md',
      colorClass: () => gainColorClass(s.daily_gain),
    },
    {
      label: '累计收益',
      value: () => fmtGainWithPct(s.total_gain, s.total_gain_pct),
      size: 'md',
      colorClass: () => gainColorClass(s.total_gain),
    },
    { label: '成本基础', value: () => fmtMoney(s.cost_basis), size: 'md' },
    { label: '在途资金', value: () => fmtMoney(s.in_transit), size: 'md' },
    { label: '持仓天数', value: () => `${s.holding_days} 天`, size: 'md' },
  ]
})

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
    <!-- 六格指标卡片 -->
    <div class="strip__card">
      <!-- 加载态 -->
      <template v-if="loading && !summary">
        <div
          v-for="n in 6"
          :key="n"
          class="strip__metric"
          :class="n === 1 ? 'strip__metric--lg' : ''"
        >
          <span class="strip__label strip__label--skeleton" />
          <span class="strip__value strip__value--skeleton" />
        </div>
      </template>

      <!-- 指标 -->
      <template v-else>
        <div
          v-for="m in metrics"
          :key="m.label"
          class="strip__metric"
          :class="[
            m.size === 'lg' ? 'strip__metric--lg' : '',
            m.colorClass?.() ?? '',
          ]"
        >
          <span class="strip__label">{{ m.label }}</span>
          <span class="strip__value">{{ m.value() }}</span>
        </div>
      </template>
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
    <div v-if="error && !summary" class="strip__error" role="alert">
      {{ error }}
      <button class="strip__error-link" type="button" @click="goSettings">
        前往设置检查 →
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
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 1px;
  border: 1px solid var(--border);
  border-radius: 12px;
  overflow: hidden;
  background: var(--border);
}

.strip__metric {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 16px 18px;
  background: var(--surface);
}

.strip__label {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-muted);
  line-height: 1.2;
}

.strip__value {
  font-size: 19px;
  font-weight: 600;
  color: var(--text-strong);
  font-variant-numeric: tabular-nums;
  line-height: 1.3;
  white-space: nowrap;
}

.strip__metric--lg .strip__value {
  font-size: 34px;
  font-weight: 700;
  letter-spacing: -0.01em;
}

/* 涨跌色 */
.strip__gain--up .strip__value {
  color: var(--up);
}

.strip__gain--down .strip__value {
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
  width: 48px;
  height: 14px;
}

.strip__value--skeleton {
  width: 120px;
  height: 26px;
  margin-top: 2px;
}

.strip__metric--lg .strip__value--skeleton {
  width: 180px;
  height: 38px;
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
  padding: 8px 4px 0;
  font-size: 12px;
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
  font-size: 13px;
  color: var(--warning, #d97706);
}

.strip__warning-link {
  flex-shrink: 0;
  padding: 0;
  border: none;
  background: transparent;
  font-size: 13px;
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
  font-size: 13px;
  color: var(--error, #ef4444);
}

.strip__error-link {
  flex-shrink: 0;
  padding: 0;
  border: none;
  background: transparent;
  font-size: 13px;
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

@media (max-width: 640px) {
  .strip__card {
    grid-template-columns: repeat(2, 1fr);
  }

  .strip__metric {
    padding: 14px 14px;
  }

  .strip__metric--lg .strip__value {
    font-size: 28px;
  }

  .strip__value {
    font-size: 17px;
  }
}

@media (max-width: 400px) {
  .strip__card {
    grid-template-columns: 1fr 1fr;
  }

  .strip__metric--lg .strip__value {
    font-size: 24px;
  }

  .strip__value {
    font-size: 15px;
  }
}
</style>