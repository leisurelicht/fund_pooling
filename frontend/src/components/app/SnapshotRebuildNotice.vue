<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted } from 'vue'
import { useSnapshotRebuild } from '@/composables/useSnapshotRebuild'
import { dateSpan, inclusiveDays } from '@/utils/date'

const { state, unavailable, check } = useSnapshotRebuild()
const first = computed(() => state.value?.ranges[0])
const last = computed(() => state.value?.ranges.at(-1))
const remaining = computed(() => state.value?.ranges.reduce(
  (sum, range) => sum + inclusiveDays(range.from_date, range.to_date), 0,
))
const failed = computed(() => state.value?.status === 'failed')

onMounted(() => {
  document.addEventListener('visibilitychange', check)
  void check()
})
onBeforeUnmount(() => document.removeEventListener('visibilitychange', check))
</script>

<template>
  <div v-if="unavailable" class="notice page warning" role="alert">
    <span>暂时无法读取快照重算进度，历史收益可能尚未更新。</span>
    <button type="button" class="ghost-button" @click="check">重试</button>
  </div>
  <div v-else-if="state?.status === 'syncing' && first && last" class="notice page" role="status">
    <span>
      <strong>正在后台补齐历史行情。</strong>
      {{ dateSpan(first.from_date, last.to_date) }} 的快照缺少净值或汇率，取得行情后会自动更新持仓和收益。
    </span>
  </div>
  <div v-else-if="state && first && last" class="notice page"
       :class="{ warning: state.status !== 'pending' }" :role="failed ? 'alert' : 'status'">
    <span>
      <strong v-if="failed">历史快照自动补算失败。</strong>
      <strong v-else-if="state.status === 'delayed'">历史快照补算耗时较长。</strong>
      <strong v-else>正在后台补齐并重算历史快照。</strong>
      {{ dateSpan(first.from_date, last.to_date) }}，还有 {{ remaining }} 天待处理。
      {{ state.error || '完成后收益会自动更新。' }}
    </span>
    <RouterLink v-if="state.status !== 'pending'" :to="{ name: 'settings', query: { ...first } }">
      {{ state.ranges.length > 1 ? '手动重算首段' : '手动重算' }}
    </RouterLink>
  </div>
</template>

<style scoped>
.notice {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 16px;
  margin-bottom: 16px;
  padding: 12px 16px;
  font-size: 14px;
  line-height: 1.6;
  border-radius: 10px;
  color: var(--accent);
  background: var(--accent-soft);
}
.warning { color: var(--warning); background: var(--warning-soft); }
a { color: inherit; font-weight: 600; text-decoration: underline; }
</style>
