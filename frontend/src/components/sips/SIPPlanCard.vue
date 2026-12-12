<script setup lang="ts">
import { missingValue } from '@/components/shared/numberDisplay'
import type { SIPPlan } from '@/types/portfolio'
import { frequencyLabel, planMoney, statusLabel } from './planDisplay'

defineProps<{ plan: SIPPlan; busy: boolean }>()
defineEmits<{ edit: [plan: SIPPlan]; changeStatus: [plan: SIPPlan, status: SIPPlan['status']] }>()
</script>

<template>
  <article :id="`sip-plan-${plan.id}`" tabindex="-1" class="sip-plan" :class="{ 'sip-plan--ended': plan.status === 'ended' }">
    <header>
      <h3 :title="plan.asset_name">{{ plan.asset_name }}</h3>
      <span class="channel" :title="plan.channel_name">{{ plan.channel_name }}</span>
    </header>
    <p>每期 {{ planMoney(plan.amount, plan.currency) }} · {{ frequencyLabel(plan) }}</p>
    <p>下次 {{ plan.next_deduction_date?.slice(5) ?? missingValue }} · 累计 {{ planMoney(plan.total_invested, plan.currency) }}</p>
    <footer>
      <span class="status" :class="`status--${plan.status}`">{{ statusLabel[plan.status] }}</span>
      <div v-if="plan.status !== 'ended'" class="actions">
        <button type="button" class="ghost-button" :disabled="busy"
          @click="$emit('changeStatus', plan, plan.status === 'active' ? 'paused' : 'active')">{{ plan.status === 'active' ? '暂停' : '恢复' }}</button>
        <button type="button" class="ghost-button" :disabled="busy" @click="$emit('edit', plan)">修改</button>
        <button type="button" class="ghost-button" :disabled="busy" @click="$emit('changeStatus', plan, 'ended')">结束</button>
      </div>
    </footer>
  </article>
</template>

<style scoped>
.sip-plan {
  display: grid;
  align-content: start;
  gap: 8px;
  min-width: 0;
  padding: 16px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--surface);
}
header, footer { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
h3, p { margin: 0; }
h3 { font-size: 15px; font-weight: 600; color: var(--text-strong); }
h3, .channel { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
p { font-size: 14px; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.channel, .status { padding: 2px 8px; border-radius: 999px; font-size: 12px; }
.channel { flex: 0 0 auto; max-width: 45%; }
.channel, .status--ended { background: var(--surface-muted); color: var(--text-muted); }
.status { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
.status--active { background: var(--ok-soft); color: var(--ok); }
.status--paused { background: var(--warning-soft); color: var(--warning); }
.status--active::before, .status--paused::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}
.actions { display: flex; gap: 4px; }
.actions button { padding: 3px 7px; font-size: 12px; border-radius: 6px; }
.sip-plan--ended, .sip-plan--ended h3 { color: var(--text-muted); }
.sip-plan--ended { background: var(--bg); }
</style>
