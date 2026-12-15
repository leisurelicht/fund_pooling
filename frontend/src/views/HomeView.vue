<script setup lang="ts">
import { onMounted, onBeforeUnmount, useTemplateRef, watch } from 'vue'
import SummaryStrip from '@/components/overview/SummaryStrip.vue'
import PositionTable from '@/components/overview/PositionTable.vue'
import DataCounts from '@/components/settings/DataCounts.vue'
import { clearReceipt, ledgerRevision } from '@/stores/ledger'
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
onBeforeUnmount(() => {
  clearInterval(timer)
  clearReceipt.value = null
})
</script>

<template>
  <div class="home">
    <div v-if="clearReceipt" class="cleared" role="status">
      <strong>本账本已清空，实际删除</strong>
      <DataCounts :counts="clearReceipt" />
      <button type="button" class="ghost-button" @click="clearReceipt = null">关闭</button>
    </div>
    <SummaryStrip ref="summaryStrip" />
    <PositionTable ref="positionTable" :summary-loading="summary?.loading ?? true" />
  </div>
</template>

<style scoped>
.cleared {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: 8px 16px;
  margin-bottom: 16px;
  padding: 16px;
  border-radius: 12px;
  background: var(--ok-soft);
  font-size: 14px;
}
.cleared strong { color: var(--ok); }
.home {
  max-width: 1240px;
  margin: 0 auto;
  padding: 32px 32px;
}

@media (max-width: 768px) {
  /* 窄屏由 .home 统一留白，让持仓指标有足够的列宽。 */
  :global(.app-main:has(> .home)) {
    padding-inline: 0;
    padding-top: 0;
  }

  .home {
    padding: 20px 16px;
  }
}
</style>
