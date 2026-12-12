<script setup lang="ts">
import { ref, watch } from 'vue'
import { ledgerRevision } from '@/composables/useRecordEntry'
import { useSIPPlans } from '@/composables/useSIPPlans'
import EmptyState from '@/components/shared/EmptyState.vue'
import SIPPlanCard from '@/components/sips/SIPPlanCard.vue'

const { result, page, loading, error, load, retry } = useSIPPlans()
const showEmptyGuide = ref(true)
watch(ledgerRevision, () => { void load(page.value) })
</script>

<template>
  <section class="page" :aria-busy="loading">
    <header class="page-header">
      <h2>定投计划</h2>
      <button v-if="result?.count" type="button" class="ghost-button" disabled>新建计划</button>
    </header>
    <div v-if="error" class="sip-error" role="alert">
      {{ error }} <button class="ghost-button" type="button" @click="retry">重试</button>
    </div>
    <p v-else-if="loading && !result" role="status">加载中…</p>
    <EmptyState v-if="result?.count === 0" title="暂无定投计划" :description="showEmptyGuide ? '新建计划暂未开放。' : undefined">
      <div v-if="showEmptyGuide" class="empty-actions">
        <button type="button" class="ghost-button" disabled>新建计划</button>
        <button type="button" class="ghost-button" @click="showEmptyGuide = false">关闭引导</button>
      </div>
    </EmptyState>
    <template v-else-if="result">
      <p v-if="result.all_ended" class="notice">没有进行中的计划</p>
      <p class="notice">当前仅支持查看计划。</p>
      <div class="sip-grid">
        <SIPPlanCard v-for="plan in result.results" :key="plan.id" :plan="plan" />
      </div>
    </template>
    <nav v-if="result && (result.next || result.previous)" aria-label="定投计划分页">
      <button type="button" class="ghost-button" :disabled="loading || !result.previous" @click="load(page - 1)">上一页</button>
      <span>第 {{ page }} 页</span>
      <button type="button" class="ghost-button" :disabled="loading || !result.next" @click="load(page + 1)">下一页</button>
    </nav>
  </section>
</template>

<style scoped>
.page-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 16px; }
h2 { margin: 0; color: var(--text-strong); font-size: 24px; }
.sip-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 300px), 1fr)); gap: 12px; }
.notice { margin: 0 0 12px; }
.notice, nav span { color: var(--text-muted); font-size: 13px; }
.empty-actions { display: flex; flex-wrap: wrap; justify-content: center; gap: 8px; }
nav { display: flex; align-items: center; justify-content: center; gap: 12px; margin-top: 16px; }
.sip-error { margin-bottom: 12px; color: var(--error); }
@media (max-width: 640px) {
  /* 与主内容已有的 40px 底部留白合并，末张卡片和分页可滚到记一笔按钮上方。 */
  .page { padding-bottom: calc(88px + env(safe-area-inset-bottom, 0px)); }
}
</style>
