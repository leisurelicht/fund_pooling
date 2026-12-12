<script setup lang="ts">
import { computed } from 'vue'
import { assetTypeLabels } from '@/components/shared/assetTypeLabels'
import { missingValue, unitPrice } from '@/components/shared/numberDisplay'
import type { AssetDetail } from '@/types/portfolio'
import { premiumPercent } from './premiumPercent'

const props = defineProps<{ asset: AssetDetail }>()
const quotes = computed(() => {
  const { is_listed, prices } = props.asset
  const nav = { label: is_listed ? '净值' : '最新净值', point: prices.nav[0] }
  return is_listed ? [{ label: '收盘价', point: prices.close[0] }, nav] : [nav]
})
const premium = computed(() => {
  const { close, nav } = props.asset.prices
  return premiumPercent(close[0]?.price, nav[0]?.price)
})
</script>

<template>
  <section class="asset-header" aria-labelledby="asset-name">
    <div class="asset-header__identity">
      <h1 id="asset-name">{{ asset.name }}</h1>
      <p>{{ assetTypeLabels[asset.type] || '其他' }} · {{ asset.risk_level?.trim() || '风险等级未提供' }}</p>
      <p><span class="asset-header__code">{{ asset.code }}</span> · {{ asset.currency }}</p>
    </div>
    <dl>
      <div v-for="quote in quotes" :key="quote.label" class="asset-header__row">
        <dt>{{ quote.label }}</dt>
        <dd>
          <template v-if="quote.point">
            <span>{{ unitPrice(quote.point.price, asset.currency) }}</span>
            <time :datetime="quote.point.date">{{ quote.point.date }}</time>
          </template>
          <span v-else title="暂无价格">{{ missingValue }}</span>
        </dd>
      </div>
      <div v-if="asset.is_listed" class="asset-header__row">
        <dt>折溢价</dt>
        <dd>{{ premium }}</dd>
      </div>
    </dl>
  </section>
</template>

<style scoped>
.asset-header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 16px 32px; }
.asset-header__identity { min-width: 0; overflow-wrap: anywhere; }
h1, p, dl, dd { margin: 0; }
h1 { color: var(--text-strong); font-size: 24px; font-weight: 600; }
p, time { color: var(--text-muted); }
p { font-size: 14px; }
.asset-header__code { white-space: pre-wrap; }
dl { display: grid; gap: 4px; max-width: 100%; font-variant-numeric: tabular-nums; }
.asset-header__row { display: grid; grid-template-columns: 4em minmax(0, 1fr); align-items: baseline; gap: 12px; }
dd { display: flex; justify-content: end; align-items: baseline; flex-wrap: wrap; gap: 0 12px; text-align: right; color: var(--text-strong); overflow-wrap: anywhere; }
time { font-size: 12px; }
</style>
