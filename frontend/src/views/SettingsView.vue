<script setup lang="ts">
import { computed, ref, useTemplateRef } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import ChannelManager from '@/components/settings/ChannelManager.vue'
import DataActions from '@/components/settings/DataActions.vue'
import DataSourceCard from '@/components/settings/DataSourceCard.vue'
import RecalculateDialog from '@/components/settings/RecalculateDialog.vue'

const route = useRoute()
const router = useRouter()
const opened = ref(false)
const sources = useTemplateRef('sources')
const suggestedRange = computed(() => {
  const { from_date, to_date } = route.query
  if (typeof from_date === 'string' && typeof to_date === 'string') {
    return { from_date, to_date }
  }
})

function closeDialog() {
  opened.value = false
  if (suggestedRange.value) {
    void router.replace({ query: { ...route.query, from_date: undefined, to_date: undefined } })
  }
}
</script>

<template>
  <div class="page settings">
    <h2>设置</h2>
    <div class="settings-grid">
      <ChannelManager />
      <DataSourceCard ref="sources" />
      <DataActions :source-pending="!!sources?.busy" @recalculate="opened = true" />
    </div>
    <RecalculateDialog
      v-if="opened || suggestedRange"
      :key="JSON.stringify(suggestedRange)"
      :initial-range="suggestedRange"
      @close="closeDialog"
    />
  </div>
</template>

<style scoped>
.settings h2 { margin: 0 0 18px; font-size: 24px; color: var(--text-strong); }
.settings-grid { display: grid; gap: 16px; align-items: start; grid-template-columns: repeat(2, minmax(0, 1fr)); }
@media (max-width: 1080px) {
  .settings-grid { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 640px) {
  .settings { margin-inline: -24px; padding-bottom: calc(88px + env(safe-area-inset-bottom, 0px)); }
  .panel { padding: 16px 12px; }
}
</style>
