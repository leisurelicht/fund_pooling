<script setup lang="ts">
import { computed, ref } from 'vue'
import { useAssetPrices, type PriceRange } from '@/composables/useAssetPrices'
import type { ChartPriceKind } from '@/types/marketData'
import type { AssetDetail } from '@/types/portfolio'
import { unitPrice } from '@/utils/numberDisplay'
import { premiumPercent } from './premiumPercent'
import { priceSeries } from './priceSeries'

const props = defineProps<{ asset: AssetDetail }>()
const ranges = [[1, '近1月'], [3, '近3月'], [12, '近1年'], ['all', '全部']] as const
const kinds = { nav: '净值', close: '收盘价' }
const range = ref<PriceRange>(1)
const kind = ref<ChartPriceKind>('nav')
const { points, loading, error, retry } = useAssetPrices(() => props.asset.code, kind, range)
const chart = computed(() => priceSeries(points.value))
const premium = computed(() => {
  const { close, nav } = props.asset.prices
  return premiumPercent(close[0]?.price, nav[0]?.price)
})
</script>

<template>
  <section class="price-chart" aria-labelledby="asset-prices">
    <header>
      <h2 id="asset-prices">价格走势</h2>
      <span v-if="asset.is_listed">当前折溢价 <strong>{{ premium }}</strong></span>
    </header>
    <div class="controls">
      <div role="group" aria-label="时间范围">
        <button v-for="[value, label] in ranges" :key="value" type="button"
                :aria-pressed="range === value" @click="range = value">{{ label }}</button>
      </div>
      <div v-if="asset.is_listed" role="group" aria-label="价格类型">
        <button v-for="(label, value) in kinds" :key="value" type="button"
                :aria-pressed="kind === value" @click="kind = value">{{ label }}</button>
      </div>
    </div>
    <p v-if="loading" role="status">正在读取价格数据…</p>
    <p v-else-if="error" role="alert">
      {{ error }} <button type="button" class="ghost-button" @click="retry">重试</button>
    </p>
    <p v-else-if="!chart" role="status">暂无价格数据</p>
    <figure v-else>
      <figcaption>
        <time :datetime="chart.last.date">{{ chart.last.date }}</time>
        {{ kinds[kind] }} <strong>{{ unitPrice(chart.last.price, asset.currency) }}</strong>
      </figcaption>
      <div class="plot">
        <div class="axis">
          <span v-for="tick in chart.ticks" :key="tick.label" :style="{ top: tick.y + '%' }">{{ tick.label }}</span>
        </div>
        <svg role="img" :aria-label="`${kinds[kind]}走势，共 ${points.length} 条价格记录`">
          <line v-for="tick in chart.ticks" :key="tick.label" :y1="tick.y + '%'" :y2="tick.y + '%'"
                x2="100%" stroke="var(--border)" />
          <circle v-if="points.length === 1" cx="50%" cy="50%" r="4" fill="var(--accent)" />
          <svg v-else viewBox="0 0 100 100" preserveAspectRatio="none">
            <polyline :points="chart.line" fill="none" stroke="var(--accent)" stroke-width="2"
                      stroke-linejoin="round" vector-effect="non-scaling-stroke" />
          </svg>
        </svg>
        <div class="dates">
          <time :datetime="chart.first.date">{{ chart.first.date }}</time>
          <time v-if="points.length > 1" :datetime="chart.last.date">{{ chart.last.date }}</time>
        </div>
      </div>
    </figure>
  </section>
</template>

<style scoped>
.price-chart { min-width: 0; font-size: 14px; font-variant-numeric: tabular-nums; }
header, .controls, [role="group"], .dates { display: flex; align-items: center; flex-wrap: wrap; }
header, .controls, .dates { justify-content: space-between; gap: 8px 12px; }
h2, figure, p { margin: 0; }
h2 { color: var(--text-strong); font-size: 18px; }
strong { color: var(--text-strong); overflow-wrap: anywhere; }
.controls { margin: 12px 0; }
[role="group"] { gap: 4px; }
[role="group"] button {
  padding: 5px 8px; border: none; border-radius: 6px; background: transparent; color: var(--text);
  font: inherit; cursor: pointer;
}
[role="group"] button:hover { background: var(--surface-muted); }
[role="group"] button[aria-pressed="true"] { background: var(--accent-soft); color: var(--accent); font-weight: 600; }
p { padding: 40px 0; text-align: center; }
p, figcaption, .plot { color: var(--text-muted); }
figcaption time { margin-right: 8px; }
.plot { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 12px; margin-top: 20px; font-size: 12px; }
.axis { display: grid; }
.axis span { grid-area: 1 / 1; position: relative; align-self: start; text-align: right; transform: translateY(-50%); }
.plot > svg { display: block; width: 100%; height: 180px; }
svg { overflow: visible; }
.dates { grid-column: 2; }
.dates time:only-child { margin: auto; }
</style>
