<script setup lang="ts">
import { onMounted, ref } from 'vue'
import type { Channel } from '@/types/portfolio'
import { fetchChannels } from '@/api/portfolio'

const props = withDefaults(defineProps<{
  modelValue?: number | null
  includeArchived?: boolean
}>(), {
  modelValue: null,
  includeArchived: false,
})

const emit = defineEmits<{
  'update:modelValue': [id: number]
}>()

const channels = ref<Channel[]>([])
const loading = ref(false)

onMounted(async () => {
  loading.value = true
  try {
    const data = await fetchChannels({
      include_archived: props.includeArchived ? '1' : '0',
    })
    channels.value = data.results.filter((c) => !c.is_archived || props.includeArchived)
  } finally {
    loading.value = false
  }
})
</script>

<template>
  <select
    class="ch-dropdown"
    :value="modelValue ?? ''"
    :disabled="loading"
    @change="emit('update:modelValue', Number(($event.target as HTMLSelectElement).value))"
  >
    <option value="" disabled>选择渠道</option>
    <option v-for="ch in channels" :key="ch.id" :value="ch.id">
      {{ ch.name }}{{ ch.is_default ? '（默认）' : '' }}{{ ch.is_archived ? '（已归档）' : '' }}
    </option>
  </select>
</template>

<style scoped>
.ch-dropdown {
  width: 100%; padding: 9px 12px; border-radius: 8px;
  border: 1px solid var(--border); background: var(--surface-muted);
  font-size: 14px; color: var(--text-strong); outline: none;
}
.ch-dropdown:focus { border-color: var(--accent); }
</style>