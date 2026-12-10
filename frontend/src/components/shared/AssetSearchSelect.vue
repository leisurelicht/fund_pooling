<script setup lang="ts">
import { ref, watch } from 'vue'
import type { Asset } from '@/types/portfolio'
import { searchAssets } from '@/api/portfolio'

const emit = defineEmits<{ select: [asset: Asset] }>()

const query = ref('')
const results = ref<Asset[]>([])
const open = ref(false)
const selected = ref<Asset | null>(null)
let timer: ReturnType<typeof setTimeout> | undefined

watch(query, () => {
  clearTimeout(timer)
  timer = setTimeout(async () => {
    if (!query.value.trim()) {
      results.value = []
      return
    }
    const data = await searchAssets(query.value)
    results.value = data.results
    open.value = results.value.length > 0
  }, 200)
})

function pick(asset: Asset) {
  selected.value = asset
  query.value = `${asset.code} ${asset.name}`
  open.value = false
  results.value = []
  emit('select', asset)
}

function clear() {
  selected.value = null
  query.value = ''
}

/** 失焦后稍等再收起，留出点击候选项的时间 */
function closeSoon() {
  window.setTimeout(() => {
    open.value = false
  }, 150)
}
</script>

<template>
  <div class="as">
    <input
      v-model="query"
      class="as__input"
      type="text"
      placeholder="输入代码或名称搜索资产"
      @focus="query ? (open = results.length > 0) : null"
      @blur="closeSoon"
    />
    <button v-if="selected" class="as__clear" type="button" @click="clear" aria-label="清除">×</button>
    <ul v-if="open && results.length" class="as__list">
      <li v-for="asset in results" :key="asset.code" class="as__item" @mousedown.prevent="pick(asset)">
        <span class="as__code">{{ asset.code }}</span>
        <span class="as__name">{{ asset.name }}</span>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.as { position: relative; }
.as__input {
  width: 100%; padding: 9px 12px; border-radius: 8px;
  border: 1px solid var(--border); background: var(--surface-muted);
  font-size: 14px; color: var(--text-strong); outline: none;
}
.as__input:focus { border-color: var(--accent); }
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
.as__item { display: flex; gap: 12px; padding: 8px 10px; border-radius: 6px; cursor: pointer; font-size: 13px; }
.as__item:hover { background: var(--surface-muted); }
.as__code { color: var(--text-muted); font-family: var(--font-mono); min-width: 56px; }
.as__name { color: var(--text-strong); }
</style>