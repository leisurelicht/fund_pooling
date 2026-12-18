<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { UserChannel } from '@/types/channels'
import { fetchUserChannels } from '@/api/channels'
import { ApiError } from '@/api/client'

const props = withDefaults(defineProps<{
  inputId?: string
  modelValue?: number | null
  archivedOnly?: boolean
  /** 筛选模式不应用组件默认样式，由父组件通过 :deep(select) 统一控制。 */
  filterMode?: boolean
}>(), {
  modelValue: null,
  archivedOnly: false,
})

const emit = defineEmits<{
  'update:modelValue': [id: number | null]
  invalidFilter: []
  select: [channel: UserChannel | null]
}>()

let active = true
onBeforeUnmount(() => { active = false })
const channels = ref<UserChannel[]>([])
// 预置平台与同名私有渠道可以并存，始终用账本 ID 区分选项。
const duplicateNames = computed(() => {
  const seen = new Set<string>()
  const duplicates = new Set<string>()
  for (const row of channels.value) {
    if (seen.has(row.name)) duplicates.add(row.name)
    seen.add(row.name)
  }
  return duplicates
})

const loading = ref(false)

const error = ref('')
const loaded = ref(false)

const invalidFilter = computed(() => props.filterMode && loaded.value && props.modelValue != null
  && !channels.value.some(channel => channel.id === props.modelValue))

function validateFilter() {
  if (invalidFilter.value) emit('invalidFilter')
}

// 浏览器前进、后退可能只改变查询参数，不会重新挂载下拉框。
watch(() => props.modelValue, validateFilter)

function select(id: number | null) {
  const channel = channels.value.find(option => option.id === id) ?? null
  emit('update:modelValue', channel?.id ?? null)
  emit('select', channel)
}

async function load() {
  loaded.value = false
  loading.value = true
  error.value = ''
  try {
    const choices: UserChannel[] = []
    let page = 1
    while (true) {
      const data = await fetchUserChannels({
        include_archived: props.filterMode || props.archivedOnly ? '1' : '0', page: String(page),
      })
      if (!active) return
      choices.push(...data.results)
      if (!data.next) break
      page++
    }
    channels.value = props.filterMode ? choices : choices.filter(ch => ch.is_archived === props.archivedOnly)
    loaded.value = true
    if (props.filterMode) validateFilter()
    else if (props.modelValue != null) select(props.modelValue)
  } catch (reason) {
    error.value = reason instanceof ApiError && reason.status === 403 ? reason.message : '渠道加载失败。'
  } finally {
    loading.value = false
  }
}
onMounted(load)
</script>

<template>
  <output v-if="loaded && !filterMode && !channels.length" :id="inputId" class="ch-empty">
    {{ archivedOnly ? '暂无已归档渠道。' : '暂无可用渠道，请先在「设置 → 渠道管理」添加渠道。' }}
  </output>
  <select
    v-else
    :id="inputId"
    :class="{ 'ch-dropdown': !filterMode }"
    :value="invalidFilter ? '' : (modelValue ?? '')"
    :disabled="loading || (!filterMode && !!error)"
    @change="select(Number(($event.target as HTMLSelectElement).value))"
  >
    <option v-if="filterMode" value="">全部渠道</option>
    <option v-else-if="!loaded" value="" disabled>{{ error ? '加载失败' : '加载中…' }}</option>
    <option v-else value="" disabled hidden>{{ archivedOnly ? '选择已归档渠道' : '选择渠道' }}</option>
    <option v-if="filterMode && modelValue != null && !loaded"
            :value="modelValue" disabled>
      {{ error ? '加载失败' : '加载中…' }}
    </option>
    <option v-for="ch in channels" :key="ch.id" :value="ch.id">
      {{ ch.name }}{{ duplicateNames.has(ch.name) ? `（${ch.preset_id ? '预置' : '私有'} #${ch.id}）` : '' }}{{ ch.is_default ? '（默认）' : '' }}{{ ch.is_archived ? '（已归档）' : '' }}
    </option>
  </select>
  <p v-if="error" role="alert">{{ error }} <button type="button" @click="load">重试</button></p>
</template>

<style scoped>
.ch-dropdown {
  width: 100%; padding: 9px 12px; border-radius: 8px;
  border: 1px solid var(--border);
  background-color: var(--surface);
  font-size: 14px; color: var(--text-strong); outline: none;
}
.ch-dropdown:focus { border-color: var(--accent); }
.ch-dropdown:disabled { background-color: var(--surface-muted); }
.ch-empty { display: block; color: var(--text-muted); font-size: 14px; }
</style>
