<script setup lang="ts">
import { computed } from 'vue'
import type { TransactionListRow } from '@/types/transactions'
import { rowActions } from './transactionDisplay'

const props = defineProps<{ row: TransactionListRow; busy: boolean }>()
const emit = defineEmits<{ action: [id: number, action: string] }>()
const actions = computed(() => rowActions(props.row))
</script>

<template>
  <div class="actions">
    <button v-for="action in actions" :key="action" type="button" :disabled="busy"
      @click="emit('action', row.id, action)">{{ action }}</button>
    <span v-if="!actions.length">—</span>
  </div>
</template>

<style scoped>
.actions { display: flex; gap: 5px; }
button { border: 0; padding: 0; background: transparent; color: var(--text-muted); font: inherit; cursor: not-allowed; }
button:not(:disabled) { color: var(--accent); cursor: pointer; }
</style>
