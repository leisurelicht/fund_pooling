<script setup lang="ts">
import { watch } from 'vue'
import { ledgerRevision } from '@/composables/useRecordEntry'
import { useSIPPlans } from '@/composables/useSIPPlans'
import EmptyState from '@/components/shared/EmptyState.vue'
import { frequencyLabel, statusLabel } from '@/components/sips/planDisplay'

const { result, page, loading, error, load, retry } = useSIPPlans()
watch(ledgerRevision, () => { void load(page.value) })
</script>

<template>
  <section class="page" :aria-busy="loading">
    <h2>定投计划</h2>
    <div v-if="error" class="sip-error" role="alert">
      {{ error }} <button class="ghost-button" type="button" @click="retry">重试</button>
    </div>
    <p v-else-if="loading && !result" role="status">加载中…</p>
    <EmptyState v-if="result?.count === 0" title="暂无定投计划" />
    <div v-else-if="result" class="sip-grid">
      <article v-for="plan in result.results" :key="plan.id" class="sip-plan">
        <header><strong>{{ plan.asset_name }}</strong> <span>{{ plan.channel_name }}</span></header>
        <p>每期 {{ plan.amount }} {{ plan.currency }} · {{ frequencyLabel(plan) }}</p>
        <p>下次 {{ plan.next_deduction_date?.slice(5) ?? '—' }} · 累计 {{ plan.total_invested }} {{ plan.currency }}</p>
        <p>{{ statusLabel[plan.status] }}</p>
      </article>
    </div>
    <nav v-if="result && (result.next || result.previous)" aria-label="定投计划分页">
      <button type="button" class="ghost-button" :disabled="loading || !result.previous" @click="load(page - 1)">上一页</button>
      <span>第 {{ page }} 页</span>
      <button type="button" class="ghost-button" :disabled="loading || !result.next" @click="load(page + 1)">下一页</button>
    </nav>
  </section>
</template>

<style scoped>
h2 { margin: 0 0 16px; color: var(--text-strong); font-size: 24px; }
.sip-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 280px), 1fr)); gap: 12px; }
.sip-plan { display: grid; gap: 8px; padding: 16px; background: var(--surface); border: 1px solid var(--border); border-radius: 12px; }
.sip-plan p { margin: 0; font-size: 14px; }
header { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
header span, nav span { color: var(--text-muted); font-size: 13px; }
nav { display: flex; align-items: center; justify-content: center; gap: 12px; margin-top: 16px; }
.sip-error { margin-bottom: 12px; color: var(--error); }
</style>
