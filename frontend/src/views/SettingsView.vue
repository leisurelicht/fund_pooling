<script setup lang="ts">
import { computed, ref, useTemplateRef } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppearanceCard from '@/components/settings/AppearanceCard.vue'
import ChannelManager from '@/components/settings/ChannelManager.vue'
import DataActions from '@/components/data-management/DataActions.vue'
import DataSourceCard from '@/components/settings/DataSourceCard.vue'
import RecalculateDialog from '@/components/settings/RecalculateDialog.vue'
import { usePageScroll } from '@/composables/usePageScroll'

const route = useRoute()
const router = useRouter()
const opened = ref(false)
const channels = useTemplateRef('channels')
const sources = useTemplateRef('sources')
usePageScroll(() => !!channels.value?.loading || !!sources.value?.loading)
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
      <ChannelManager ref="channels" />
      <DataSourceCard ref="sources" />
      <DataActions :source-pending="!!sources?.busy" @recalculate="opened = true" />
      <AppearanceCard />
      <section class="panel reminder" aria-labelledby="reminder-title">
        <h3 id="reminder-title">提醒</h3>
        <p>定投扣款提醒将在后续版本上线，暂不提供入口</p>
      </section>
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
.reminder { grid-column: 1 / -1; }
.reminder p { margin: 0; font-size: 14px; }
.settings :deep([role="switch"]) {
  flex: none; width: 44px; height: 44px; padding: 0; border: 0; border-radius: 12px;
  background: transparent; cursor: pointer; position: relative;
}
.settings :deep([role="switch"])::before, .settings :deep([role="switch"])::after {
  content: ''; position: absolute; border-radius: 12px;
}
.settings :deep([role="switch"])::before { inset: 10px 2px; background: var(--text-muted); }
.settings :deep([role="switch"])::after { top: 12px; left: 4px; width: 20px; height: 20px; background: white; }
.settings :deep([role="switch"][aria-checked="true"])::before { background: var(--accent); }
.settings :deep([role="switch"][aria-checked="true"])::after { transform: translateX(16px); }
.settings :deep([role="switch"]):disabled { cursor: wait; opacity: 0.6; }
@media (max-width: 1080px) {
  .settings-grid { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 640px) {
  .settings { margin-inline: -24px; }
  .panel { padding: 16px 12px; }
}
</style>
