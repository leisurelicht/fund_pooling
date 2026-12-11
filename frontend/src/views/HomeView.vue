<script setup lang="ts">
import SummaryStrip from '@/components/overview/SummaryStrip.vue'
import PositionTable from '@/components/overview/PositionTable.vue'
import RecordEntry from '@/components/overview/RecordEntry.vue'
</script>

<template>
  <div class="home">
    <SummaryStrip />
    <PositionTable />
    <RecordEntry />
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
