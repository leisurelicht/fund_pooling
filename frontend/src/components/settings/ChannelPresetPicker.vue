<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { fetchChannelPresets } from '@/api/channels'
import { ApiError } from '@/api/client'
import { channelTypes, type Channel } from '@/types/channels'

const props = defineProps<{ selected: Channel | null; busy: boolean }>()
const emit = defineEmits<{ select: [channel: Channel | null] }>()
const catalog = ref<Channel[]>([])
const query = ref('')
const loading = ref(false)
const error = ref('')
let active = true

const groups = computed(() => {
  const term = query.value.trim().toLowerCase()
  return Object.entries(channelTypes).map(([type, label]) => ({
    type, label,
    items: catalog.value.filter(row =>
      row.type === type && (row.name.toLowerCase().includes(term) || label.includes(term)),
    ),
  })).filter(group => group.items.length)
})

function search(value: string) {
  query.value = value
  if (props.selected && !groups.value.some(group => group.items.some(item => item.id === props.selected?.id))) {
    emit('select', null)
  }
}

async function load() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const presets = await fetchChannelPresets()
    if (active) catalog.value = presets
  } catch (reason) {
    error.value = reason instanceof ApiError && reason.status === 403 ? reason.message : '预置渠道加载失败。'
  } finally {
    loading.value = false
  }
}

onMounted(load)
onBeforeUnmount(() => { active = false })
</script>

<template>
  <div class="picker">
    <input type="search" class="field__input" placeholder="搜索平台名称或类型" aria-label="搜索预置渠道"
           :value="query" :disabled="busy" @input="search(($event.target as HTMLInputElement).value)" />
    <p v-if="loading" role="status">正在加载预置渠道…</p>
    <p v-else-if="error" role="alert">
      {{ error }} <button type="button" class="ghost-button" @click="load">重试</button>
    </p>
    <p v-else-if="!groups.length" role="status">没有匹配的预置渠道，可切换到「私有渠道」自行创建。</p>
    <div v-else class="catalog" aria-label="预置渠道列表" role="group">
      <section v-for="group in groups" :key="group.type">
        <h4>{{ group.label }}</h4>
        <div class="options">
          <button v-for="row in group.items" :key="row.id" type="button"
                  :disabled="busy || (row.user_channel_id !== null && !row.is_archived)"
                  :aria-pressed="selected?.id === row.id" @click="emit('select', row)">
            <span>{{ row.name }}</span>
            <small v-if="row.is_archived">已归档</small>
            <small v-else-if="row.user_channel_id !== null">已添加</small>
            <svg v-else-if="selected?.id === row.id" aria-hidden="true" width="16" height="16" viewBox="0 0 16 16">
              <path d="m3 8 3 3 7-7" stroke="currentColor" stroke-width="2" stroke-linecap="round" fill="none" />
            </svg>
          </button>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.picker { margin-top: 14px; }
input { width: 100%; padding: 10px 12px; }
p { color: var(--text-muted); margin: 18px 0; text-align: center; }
p[role="alert"] { color: var(--error); }
.catalog { max-height: min(38dvh, 330px); overflow: auto; overscroll-behavior: contain; padding: 0 4px 4px; margin: 6px -4px 0; }
h4 { color: var(--text-muted); font-size: 12px; font-weight: 500; margin: 10px 0 5px; }
.options { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }
.options button {
  display: flex; align-items: center; justify-content: space-between; gap: 4px; min-height: 41px;
  text-align: left; padding: 8px 10px; font: inherit; border-radius: 9px;
  border: 1px solid var(--border); background: var(--surface); color: var(--text-strong); cursor: pointer;
}
.options button:disabled { color: var(--text-muted); background: var(--surface-muted); cursor: default; }
.options button:hover:not(:disabled), .options button[aria-pressed="true"] {
  border-color: var(--accent); background: var(--accent-soft); color: var(--accent);
}
small, svg { flex: none; }
small { font-size: 11px; color: var(--text-muted); }
@media (max-width: 420px) {
  .options button { font-size: 13px; padding-inline: 7px; flex-wrap: wrap; }
}
</style>
