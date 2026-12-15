<script setup lang="ts">
import { onMounted, onBeforeUnmount, useTemplateRef, watch } from 'vue'
import SummaryStrip from '@/components/overview/SummaryStrip.vue'
import PositionTable from '@/components/overview/PositionTable.vue'
import { ledgerRevision } from '@/stores/ledger'
const summary = useTemplateRef('summaryStrip')
const positions = useTemplateRef('positionTable')

function refresh(periodic = false) {
  void summary.value?.refresh(periodic)
  void positions.value?.refresh(periodic)
}

// 指标和持仓共用同一轮刷新，保留持仓的分组、页码与排序。
watch(ledgerRevision, () => refresh())
let timer: ReturnType<typeof setInterval>
onMounted(() => { timer = setInterval(() => refresh(true), 60_000) })
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <div class="home">
    <SummaryStrip ref="summaryStrip" />
    <PositionTable ref="positionTable" :summary-loading="summary?.loading ?? true" />
  </div>
</template>

<style scoped>
.home {
  max-width: 1240px;
  margin: 0 auto;
  padding: 32px 32px;
}

@media (max-width: 640px) {
  /* 窄屏由 .home 统一留白，让持仓指标有足够的列宽。 */
  :global(.app-main:has(> .home)) {
    padding: 0;
  }

  .home {
    padding: 20px 16px;
  }
}
</style>
