<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ledgerRevision } from '@/composables/useRecordEntry'
import { fetchAsset } from '@/api/portfolio'
import type { AssetDetail } from '@/types/portfolio'

const route = useRoute()
const asset = ref<AssetDetail | null>(null)
const error = ref('')
watch([() => String(route.params.code), ledgerRevision], async ([code], _, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  asset.value = null
  error.value = ''
  try {
    const result = await fetchAsset(code)
    if (current) asset.value = result
  } catch (e) {
    if (current) error.value = e instanceof Error ? e.message : '读取资产失败'
  }
}, { immediate: true })
</script>

<template>
  <div class="page">
    <template v-if="asset">
      <h2>{{ asset.name }}</h2>
      <p>{{ asset.code }} · {{ asset.currency }}</p>
      <dl><dt>年化收益率（XIRR）</dt><dd>{{ asset.annualized_return == null ? '—' : Number(asset.annualized_return).toFixed(2) + '%' }}</dd></dl>
    </template>
    <p v-else-if="error" role="alert">{{ error }}</p>
    <p v-else>正在读取资产…</p>
  </div>
</template>
