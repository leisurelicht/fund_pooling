<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import type { Channel } from '@/types/portfolio'
import { fetchChannels } from '@/api/portfolio'

const props = withDefaults(defineProps<{
  inputId?: string
  modelValue?: number | null
  archivedOnly?: boolean
}>(), {
  modelValue: null,
  archivedOnly: false,
})

const emit = defineEmits<{
  'update:modelValue': [id: number | null]
  select: [channel: Channel | null]
}>()

let active = true
onBeforeUnmount(() => { active = false })
const channels = ref<Channel[]>([])
const loading = ref(false)

const error = ref('')

function select(id: number | null) {
  const channel = channels.value.find(option => option.id === id) ?? null
  emit('update:modelValue', channel?.id ?? null)
  emit('select', channel)
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const choices: Channel[] = []
    let page = 1
    while (true) {
      const data = await fetchChannels({
        include_archived: props.archivedOnly ? '1' : '0', page: String(page),
      })
      if (!active) return
      choices.push(...data.results)
      if (!data.next) break
      page++
    }
    channels.value = choices.filter(ch => ch.is_archived === props.archivedOnly)
    if (props.modelValue != null) select(props.modelValue)
  } catch {
    error.value = '渠道加载失败。'
  } finally {
    loading.value = false
  }
}
onMounted(load)
</script>

<template>
  <select
    :id="inputId"
    class="ch-dropdown"
    :value="modelValue ?? ''"
    :disabled="loading"
    @change="select(Number(($event.target as HTMLSelectElement).value))"
  >
    <option value="" disabled>{{ archivedOnly ? '选择已归档渠道' : '选择渠道' }}</option>
    <option v-for="ch in channels" :key="ch.id" :value="ch.id">
      {{ ch.name }}{{ ch.is_default ? '（默认）' : '' }}{{ ch.is_archived ? '（已归档）' : '' }}
    </option>
  </select>
  <p v-if="error" role="alert">{{ error }} <button type="button" @click="load">重试</button></p>
  <p v-else-if="archivedOnly && !loading && !channels.length" role="status">暂无已归档渠道。</p>
</template>

<style scoped>
.ch-dropdown {
  width: 100%; padding: 9px 12px; border-radius: 8px;
  border: 1px solid var(--border); background: var(--surface-muted);
  font-size: 14px; color: var(--text-strong); outline: none;
}
.ch-dropdown:focus { border-color: var(--accent); }
</style>
