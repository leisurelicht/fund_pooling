<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AssetHeader from '@/components/asset-detail/AssetHeader.vue'
import HoldingsSummary from '@/components/asset-detail/HoldingsSummary.vue'
import PriceChart from '@/components/asset-detail/PriceChart.vue'
import { useAssetDetail } from '@/composables/useAssetDetail'

const route = useRoute()
const router = useRouter()
const { asset, prices, holdings, recentTransactions, loading, error, retry } = useAssetDetail(
  () => String(route.params.code || route.query.code || ''),
)
const priceGroups = computed(() => prices.value ?? { nav: [], close: [], iopv: [] })
function goBack() {
  const back = router.options.history.state.back
  if (typeof back === 'string' && ['home', 'transactions'].includes(String(router.resolve(back).name))) {
    router.back()
  } else {
    void router.push({ name: 'home' })
  }
}
</script>

<template>
  <article class="page detail">
    <button type="button" class="ghost-button detail__back" @click="goBack">← 返回</button>
    <p v-if="loading" role="status">正在读取资产…</p>
    <p v-else-if="error" role="alert">{{ error }} <button type="button" class="ghost-button" @click="retry">重试</button></p>
    <template v-else-if="asset">
      <AssetHeader :asset="asset" />
      <section aria-labelledby="asset-holdings">
        <h2 id="asset-holdings">我的持仓</h2>
        <HoldingsSummary
          :holdings="holdings"
          :annualized-return="asset.annualized_return"
          :currency="asset.currency"
        />
      </section>
      <section aria-labelledby="asset-prices">
        <h2 id="asset-prices">价格走势</h2>
        <PriceChart :code="asset.code" :is-listed="asset.is_listed" :latest-prices="priceGroups" />
      </section>
      <section aria-labelledby="asset-transactions">
        <h2 id="asset-transactions">最近交易</h2>
        <p>{{ recentTransactions.length ? `最近 ${recentTransactions.length} 笔交易 · 最新交易日 ${recentTransactions[0]?.trade_date}` : '暂无交易记录' }}</p>
      </section>
    </template>
  </article>
</template>

<style scoped>
.detail { display: grid; gap: 16px; }
.detail__back { justify-self: start; }
section { padding: 16px 20px; background: var(--surface); border: 1px solid var(--border); border-radius: 10px; }
h2, p, dl, dd { margin: 0; }
h2 { color: var(--text-strong); font-size: 18px; }
dl { display: flex; align-items: baseline; gap: 12px; }
dd { overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
</style>
