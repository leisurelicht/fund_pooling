<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router'
import AssetHeader from '@/components/asset-detail/AssetHeader.vue'
import HoldingsSummary from '@/components/asset-detail/HoldingsSummary.vue'
import PriceChart from '@/components/asset-detail/PriceChart.vue'
import PriceList from '@/components/asset-detail/PriceList.vue'
import RecentTransactions from '@/components/asset-detail/RecentTransactions.vue'
import { useAssetDetail } from '@/composables/useAssetDetail'

const route = useRoute()
const router = useRouter()
const { asset, recentTransactions, loading, error, retry } = useAssetDetail(
  () => String(route.params.code || route.query.code || ''),
)

function goBack() {
  const back = router.options.history.state.back
  if (typeof back === 'string' && back.startsWith('/') && !back.startsWith('//')
      && ['home', 'transactions'].includes(String(router.resolve(back).name))) {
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
    <template v-if="asset">
      <AssetHeader :asset="asset" />
      <HoldingsSummary
        :holdings="asset.holdings"
        :totals="asset.totals"
        :annualizedReturn="asset.annualized_return"
      />
      <PriceChart :key="asset.code" :asset="asset" />
      <PriceList :key="'prices-' + asset.code" :asset="asset" />
      <RecentTransactions :code="asset.code" :transactions="recentTransactions" />
    </template>
  </article>
</template>

<style scoped>
.detail { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; }
.detail__back { justify-self: start; }
section { padding: 16px 20px; background: var(--surface); border: 1px solid var(--border); border-radius: 10px; }
p { margin: 0; }
</style>
