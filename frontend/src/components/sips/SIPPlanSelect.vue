<script setup lang="ts">
import { computed, ref } from 'vue'
import { useSIPPlans } from '@/composables/useSIPPlans'
import type { SIPPlan } from '@/types/portfolio'
import { frequencyLabel, statusLabel } from './planDisplay'

const props = defineProps<{ assetCode: string; channelId: number; required?: boolean }>()
const planId = defineModel<number | null>({ required: true })
const { result, page, loading, error, load, retry } = useSIPPlans(() => ({
  asset_code: props.assetCode, channel_id: props.channelId,
}))
const selected = ref<SIPPlan | null>(null)
const options = computed(() => {
  const rows = result.value?.results ?? []
  const old = selected.value
  return old && old.id === planId.value && !rows.some(row => row.id === old.id) ? [old, ...rows] : rows
})

function choose(event: Event) {
  const id = Number((event.target as HTMLSelectElement).value)
  selected.value = options.value.find(plan => plan.id === id) ?? null
  planId.value = selected.value?.id ?? null
}
</script>

<template>
  <div class="sip-picker">
    <label for="re-plan">关联定投计划（{{ required ? '必填' : '选填' }}）</label>
    <select id="re-plan" name="sip_plan_id" :value="planId ?? ''" :required="required" :disabled="loading" @change="choose">
      <option value="">{{ required ? '选择原定投计划' : '不关联定投计划' }}</option>
      <option v-for="p in options" :key="p.id" :value="p.id">
        #{{ p.id }} · {{ statusLabel[p.status] }} · {{ frequencyLabel(p) }} {{ p.amount }} {{ p.currency }} · {{ p.start_date }} 起
      </option>
    </select>
    <p v-if="error" role="alert">{{ error }} <button type="button" @click="retry">重试</button></p>
    <p v-else-if="loading" role="status">正在查询定投计划…</p>
    <p v-else-if="result?.count === 0" role="status">此资产和渠道没有关联计划</p>
    <nav v-if="result && (result.next || result.previous)" aria-label="关联计划分页">
      <button type="button" class="ghost-button" :disabled="loading || !result.previous" @click="load(page - 1)">上一页</button>
      <span>第 {{ page }} 页</span>
      <button type="button" class="ghost-button" :disabled="loading || !result.next" @click="load(page + 1)">下一页</button>
    </nav>
  </div>
</template>

<style scoped>
.sip-picker { display: grid; gap: 6px; }
label, p, nav { color: var(--text-muted); font-size: 13px; }
p { margin: 0; }
select { width: 100%; min-width: 0; padding: 9px 12px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface-muted); color: var(--text-strong); font: inherit; }
nav { display: flex; align-items: center; gap: 12px; }
</style>
