<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import RecalculateDialog from '@/components/settings/RecalculateDialog.vue'

const route = useRoute()
const router = useRouter()
const opened = ref(false)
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
    <section class="panel">
      <h3>数据管理</h3>
      <button class="ghost-button" type="button" @click="opened = true">重算快照</button>
    </section>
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
.panel { max-width: 600px; }
</style>
