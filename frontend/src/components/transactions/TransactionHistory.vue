<script setup lang="ts">
import type { TransactionReceipt } from '@/types/transactions'
defineProps<{ row: TransactionReceipt; hideHeading?: boolean }>()
const statuses = { pending: '待确认', confirmed: '已确认', failed: '失败', voided: '已作废' }
const timestamp = (value: string) => new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
</script>

<template>
  <section aria-label="操作历史">
    <h3 v-if="!hideHeading">操作历史</h3>
    <p v-for="change in row.status_changes" :key="change.id">
      {{ timestamp(change.occurred_at) }} · {{ statuses[change.previous_status] }} → {{ statuses[change.new_status] }}
      <span v-if="change.replacement_id != null"> · 首次补位 #{{ change.replacement_id }}</span>
    </p>
    <p v-for="event in row.reconciliations" :key="event.occurred_at">{{ timestamp(event.occurred_at) }} · {{ event.decision }}（原笔 #{{ event.original_id }}，核对补位 #{{ event.replacement_id }}）</p>
    <p v-if="!row.status_changes.length && !row.reconciliations.length">暂无作废、恢复或核对记录</p>
  </section>
</template>

<style scoped>
section { padding: 8px 0; border-top: 1px solid var(--border); }
h3, p { margin: 0 0 8px; }
</style>
