<script setup lang="ts">
import { computed, ref } from 'vue'
import { useAssetPrices } from '@/composables/useAssetPrices'
import type { AssetPrice, AssetPriceKind } from '@/types/portfolio'
import { chartGeometry, formatAxisPrice, type PriceRange } from './priceChart'
import { premiumPercent } from './premiumPercent'

const props = defineProps<{
  code: string
  isListed: boolean
  latestPrices: Record<'nav' | 'close' | 'iopv', AssetPrice[]>
}>()

const selectedKind = ref<AssetPriceKind>('nav')
const selectedRange = ref<PriceRange>('1m')
const kind = computed<AssetPriceKind>(() => props.isListed ? selectedKind.value : 'nav')
const { prices, loading, error, retry } = useAssetPrices(
  () => props.code,
  kind,
  selectedRange,
)
const geometry = computed(() => chartGeometry(prices.value))
const premium = computed(() => premiumPercent(
  props.latestPrices.close[0]?.price,
  props.latestPrices.nav[0]?.price,
))
const rangeOptions: { value: PriceRange; label: string }[] = [
  { value: '1m', label: '近1月' },
  { value: '3m', label: '近3月' },
  { value: '1y', label: '近1年' },
  { value: 'all', label: '全部' },
]

function axisLabel(fraction: number): string {
  if (!geometry.value) return ''
  return formatAxisPrice(geometry.value.min + (geometry.value.max - geometry.value.min) * fraction)
}
</script>

<template>
  <div class="price-chart">
    <div class="price-chart__toolbar">
      <div v-if="isListed" class="price-chart__group" aria-label="价格类型">
        <button
          v-for="option in [{ value: 'nav', label: '净值' }, { value: 'close', label: '收盘价' }]"
          :key="option.value"
          type="button"
          :aria-pressed="selectedKind === option.value"
          @click="selectedKind = option.value as AssetPriceKind"
        >{{ option.label }}</button>
      </div>
      <div class="price-chart__group" aria-label="时间范围">
        <button
          v-for="option in rangeOptions"
          :key="option.value"
          type="button"
          :aria-pressed="selectedRange === option.value"
          @click="selectedRange = option.value"
        >{{ option.label }}</button>
      </div>
      <p v-if="isListed" class="price-chart__premium">当前折溢价 <strong>{{ premium }}</strong></p>
    </div>

    <p v-if="loading" class="price-chart__message" role="status">正在读取价格…</p>
    <p v-else-if="error" class="price-chart__message" role="alert">
      {{ error }} <button type="button" class="price-chart__retry" @click="retry">重试</button>
    </p>
    <p v-else-if="!geometry" class="price-chart__message">暂无价格数据</p>
    <div v-else class="price-chart__plot">
      <svg viewBox="0 0 720 260" role="img" aria-label="价格走势折线图" preserveAspectRatio="none">
        <line x1="52" y1="18" x2="52" y2="232" class="price-chart__axis" />
        <line x1="52" y1="232" x2="708" y2="232" class="price-chart__axis" />
        <line x1="52" y1="125" x2="708" y2="125" class="price-chart__grid" />
        <text x="46" y="23" text-anchor="end" class="price-chart__tick">{{ axisLabel(1) }}</text>
        <text x="46" y="129" text-anchor="end" class="price-chart__tick">{{ axisLabel(0.5) }}</text>
        <text x="46" y="235" text-anchor="end" class="price-chart__tick">{{ axisLabel(0) }}</text>
        <path :d="geometry.path" class="price-chart__line" />
      </svg>
      <div class="price-chart__dates" aria-hidden="true">
        <time v-for="(date, index) in geometry.dates" :key="`${date}-${index}`" :datetime="date">{{ date }}</time>
      </div>
      <p class="price-chart__count">{{ prices.length }} 个价格记录</p>
    </div>
  </div>
</template>

<style scoped>
.price-chart { display: grid; gap: 16px; min-width: 0; }
.price-chart__toolbar, .price-chart__group { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.price-chart__toolbar { justify-content: space-between; }
.price-chart__group button { padding: 6px 10px; border: 1px solid var(--border); border-radius: 7px; background: var(--surface); color: var(--text-muted); cursor: pointer; }
.price-chart__group button[aria-pressed="true"] { border-color: var(--accent); background: var(--accent-soft); color: var(--accent); }
.price-chart__premium, .price-chart__message, .price-chart__count { margin: 0; color: var(--text-muted); font-size: 14px; }
.price-chart__premium strong { color: var(--text-strong); font-variant-numeric: tabular-nums; }
.price-chart__plot { min-width: 0; }
svg { display: block; width: 100%; height: 260px; overflow: visible; }
.price-chart__axis { stroke: var(--border); stroke-width: 1; }
.price-chart__grid { stroke: var(--border); stroke-width: 1; stroke-dasharray: 3 5; }
.price-chart__tick { fill: var(--text-muted); font-size: 10px; }
.price-chart__line { fill: none; stroke: var(--accent); stroke-width: 2.5; stroke-linecap: round; stroke-linejoin: round; vector-effect: non-scaling-stroke; }
.price-chart__dates { display: flex; justify-content: space-between; gap: 8px; color: var(--text-muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.price-chart__dates time { overflow-wrap: anywhere; }
.price-chart__count { text-align: right; }
.price-chart__retry { margin-left: 8px; border: 0; background: none; color: var(--accent); cursor: pointer; text-decoration: underline; }
@media (max-width: 480px) {
  .price-chart__toolbar { align-items: flex-start; }
  .price-chart__premium { width: 100%; }
  svg { height: 220px; }
  .price-chart__dates time { font-size: 10px; }
}
</style>
