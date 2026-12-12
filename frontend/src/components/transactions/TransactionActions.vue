<script setup lang="ts">
import { computed } from 'vue'
import type { TransactionListRow } from '@/types/portfolio'
import { rowActions } from './transactionDisplay'

const props = defineProps<{ row: TransactionListRow; busy: boolean }>()
const emit = defineEmits<{ action: [id: number, action: string] }>()
const actions = computed(() => rowActions(props.row))
const available = ['撤销', '作废', '恢复为待确认', '确认', '登记剩余结果', '查看回单', '操作历史']
</script>

<template>
  <div class="actions">
    <button v-for="action in actions" :key="action" type="button" :disabled="busy || !available.includes(action)"
      :title="available.includes(action) ? undefined : action + '功能尚未开放'" @click="emit('action', row.id, action)">{{ action }}</button>
    <span v-if="!actions.length">—</span>
  </div>
</template>

<style scoped>
.actions { display: flex; gap: 5px; }
button { border: 0; padding: 0; background: transparent; color: var(--text-muted); font: inherit; cursor: not-allowed; }
button:not(:disabled) { color: var(--accent); cursor: pointer; }
</style>
