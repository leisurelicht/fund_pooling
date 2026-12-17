<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, useTemplateRef, watch } from 'vue'
import SummaryStrip from '@/components/overview/SummaryStrip.vue'
import PositionList from '@/components/overview/PositionList.vue'
import DataCounts from '@/components/data-management/DataCounts.vue'
import { usePositions } from '@/composables/usePositions'
import { snapshotRevision } from '@/composables/useSnapshotRebuild'
import { clearReceipt, ledgerRevision } from '@/stores/ledger'
const summary = useTemplateRef('summaryStrip')
const list = useTemplateRef<{ tableScroller: HTMLElement | null }>('positionList')
const tableScroller = computed(() => list.value?.tableScroller ?? null)
const positions = usePositions(tableScroller, () => summary.value?.loading === false)
const { showMore, showReturnBasis } = positions

function refresh(periodic = false) {
  void summary.value?.refresh(periodic)
  void positions.refresh(periodic)
}

// 指标和持仓共用同一轮刷新，保留持仓的分组、页码与排序。
watch([ledgerRevision, snapshotRevision], () => refresh())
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
    <SummaryStrip ref="summaryStrip" v-model:show-more="showMore" v-model:show-return-basis="showReturnBasis" />
    <PositionList ref="positionList" :state="positions" />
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
:global(.app-main:has(> .home)) {
  padding-inline: var(--layout-inset);
}

@media (max-width: 768px) {
  :global(.app-main:has(> .home)) {
    padding-top: 0;
  }

  .home {
    padding-block: 20px;
  }
}
</style>
