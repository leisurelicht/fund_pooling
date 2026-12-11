<script setup lang="ts">
import SummaryStrip from '@/components/overview/SummaryStrip.vue'
</script>

<template>
  <div class="home">
    <SummaryStrip />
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
