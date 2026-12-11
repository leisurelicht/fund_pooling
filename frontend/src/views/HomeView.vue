<script setup lang="ts">
import { ref } from 'vue'
import SummaryStrip from '@/components/overview/SummaryStrip.vue'
import PositionTable from '@/components/overview/PositionTable.vue'
import RecordEntry from '@/components/overview/RecordEntry.vue'

const recordEntryRef = ref<InstanceType<typeof RecordEntry> | null>(null)
</script>

<template>
  <div class="home">
    <SummaryStrip />
    <PositionTable @record="recordEntryRef?.open()" />
    <RecordEntry ref="recordEntryRef" />
  </div>
</template>

<style scoped>
.home {
  max-width: 960px;
  margin: 0 auto;
  padding: 32px 24px;
}

@media (max-width: 640px) {
  .home {
    padding: 20px 16px;
  }
}
</style>
