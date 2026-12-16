<script setup lang="ts">
import { ref, watch } from 'vue'
import { searchAssets } from '@/api/marketData'
import type { Paginated } from '@/types/pagination'
import type { Asset } from '@/types/marketData'

const asset = defineModel<Asset | null>({ required: true })
const query = ref('')
const page = ref(1)
const retry = ref(0)
const results = ref<Paginated<Asset> | null>(null)
const error = ref('')

watch(query, () => { page.value = 1 }, { flush: 'sync' })
watch([query, page, retry], ([term, target], _, cleanup) => {
  let current = true
  asset.value = null
  results.value = null
  error.value = ''
  const timer = setTimeout(async () => {
    try {
      const data = await searchAssets(term.trim(), target)
      if (current) results.value = data
    } catch {
      if (current) error.value = '资产加载失败。'
    }
  }, term ? 180 : 0)
  cleanup(() => { current = false; clearTimeout(timer) })
}, { immediate: true })

function select(event: Event) {
  const code = (event.target as HTMLSelectElement).value
  asset.value = results.value?.results.find(row => row.code === code && row.status !== 'liquidated') ?? null
}
</script>

<template>
  <label>搜索资产<input v-model="query" type="search" placeholder="输入代码或名称" /></label>
  <label>资产
    <select :value="asset?.code ?? ''" :disabled="!results" required @change="select">
      <option disabled value="">{{ results?.count === 0 ? '未找到匹配的资产' : '选择资产' }}</option>
      <option v-for="row in results?.results" :key="row.code" :value="row.code" :disabled="row.status === 'liquidated'">
        {{ row.code }} {{ row.name }}{{ row.status === 'liquidated' ? '（已清盘）' : '' }}
      </option>
    </select>
  </label>
  <p v-if="error" role="alert">{{ error }} <button type="button" @click="retry++">重试</button></p>
  <div v-if="results?.previous || results?.next" aria-label="资产搜索分页" class="pages">
    <button type="button" :disabled="!results.previous" @click="page--">上一页</button>
    <span>第 {{ page }} 页</span>
    <button type="button" :disabled="!results.next" @click="page++">下一页</button>
  </div>
</template>

<style scoped>
.pages { display: flex; align-items: center; gap: 8px; font-size: 13px; }
</style>
