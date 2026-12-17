<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Asset } from '@/types/marketData'
import AssetCreateFields from './AssetCreateFields.vue'
import { searchAssets } from '@/api/marketData'

defineProps<{ inputId?: string }>()
const emit = defineEmits<{ select: [asset: Asset]; clear: [] }>()

const query = ref('')
const results = ref<Asset[]>([])
const open = ref(false)
const selected = ref<Asset | null>(null)
const error = ref('')
const creating = ref(false)
const searchVersion = ref(0)
const conflict = ref('')
const searched = ref(false)
const canCreate = computed(() => !results.value.some(asset => asset.code === query.value.trim()))

function showExisting(code: string) {
  creating.value = false
  conflict.value = `代码 ${code} 已存在，请核对搜索结果后选择。`
  query.value = code
  searchVersion.value++
}

watch([query, searchVersion], ([term], _, onCleanup) => {
  searched.value = false
  results.value = []
  open.value = false
  error.value = ''
  if (!term.trim() || selected.value) return
  let active = true
  const timer = setTimeout(async () => {
    try {
      const data = await searchAssets(term.trim())
      if (!active) return
      searched.value = true
      results.value = data.results
      open.value = true
    } catch {
      if (active) error.value = '资产搜索失败，请重新搜索。'
    }
  }, 200)
  onCleanup(() => { active = false; clearTimeout(timer) })
})

function edit(text: string) {
  creating.value = false
  conflict.value = ''
  if (selected.value) {
    selected.value = null
    emit('clear')
  }
  query.value = text
}

function pick(asset: Asset) {
  creating.value = false
  conflict.value = ''
  selected.value = asset
  query.value = `${asset.code} ${asset.name}`
  open.value = false
  results.value = []
  emit('select', asset)
}

/** 键盘焦点留在结果列表时继续显示。 */
function closeOutside(event: FocusEvent) {
  const root = event.currentTarget as HTMLElement
  if (!root.contains(event.relatedTarget as Node | null)) open.value = false
}
</script>

<template>
  <div class="as" @focusout="closeOutside">
    <input
      :id="inputId"
      :value="query"
      @input="edit(($event.target as HTMLInputElement).value)"
      class="as__input"
      type="text"
      placeholder="输入代码或名称搜索资产"
      :disabled="creating"
      @focus="open = searched && !selected"
    />
    <button v-if="selected" class="as__clear" type="button" @click="edit('')" aria-label="清除资产">×</button>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="conflict" role="status">{{ conflict }}</p>
    <p v-if="!creating && open && !results.length" role="status">未找到匹配的资产</p>
    <AssetCreateFields v-if="creating" :term="query.trim()" @created="pick" @existing="showExisting" @cancel="creating = false; open = true" />
    <ul v-if="open && !creating" class="as__list">
      <li v-for="asset in results" :key="asset.code">
        <button type="button" class="as__item" @mousedown.prevent @click="pick(asset)">
          <span class="as__code">{{ asset.code }}</span>
          <span class="as__name">{{ asset.name }}</span>
        </button>
      </li>
      <li v-if="canCreate">
        <button type="button" class="as__item" @mousedown.prevent @click="creating = true">新建资产</button>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.as { position: relative; }
.as__input {
  width: 100%; padding: 9px 12px; border-radius: 8px;
  border: 1px solid var(--border); background: var(--surface);
  font-size: 14px; color: var(--text-strong); outline: none;
}
.as__input:focus { border-color: var(--accent); }
.as__input:disabled { background: var(--surface-muted); }
.as__clear {
  position: absolute; right: 8px; top: 50%; transform: translateY(-50%);
  border: none; background: none; font-size: 18px; cursor: pointer;
  color: var(--text-muted); line-height: 1;
}
.as__list {
  position: absolute; top: 100%; left: 0; right: 0; z-index: 300;
  background: var(--surface); border: 1px solid var(--border);
  border-radius: 8px; max-height: 200px; overflow-y: auto;
  margin: 2px 0 0; padding: 4px; list-style: none;
}
.as__item { width: 100%; border: 0; background: transparent; display: flex; gap: 12px; padding: 8px 10px; border-radius: 6px; cursor: pointer; font-size: 13px; }
.as__item:hover { background: var(--surface-muted); }
.as__code { color: var(--text-muted); font-family: var(--font-mono); min-width: 56px; }
.as__name { color: var(--text-strong); }
</style>
