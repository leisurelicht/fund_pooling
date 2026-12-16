<script setup lang="ts">
import type { TransactionInput, TransferInput } from '@/types/transactions'

const props = defineProps<{ entry: TransactionInput | TransferInput; busy: boolean }>()
defineEmits<{ retry: []; close: [] }>()
const query = {
  type: 'type' in props.entry ? props.entry.type : 'transfer',
  asset_code: props.entry.asset_code,
  date_from: props.entry.trade_date,
  date_to: props.entry.trade_date,
}
</script>

<template>
  <div class="retry">
    <p role="alert">未收到保存结果，这笔交易可能已入账。重试会沿用原内容。若需修改，请先核对流水，避免重复记账。</p>
    <RouterLink :to="{ name: 'transactions', query }" target="_blank" rel="noopener">在新标签页核对流水</RouterLink>
    <footer class="re__footer">
      <button type="button" class="ghost-button" :disabled="busy" @click="$emit('close')">关闭</button>
      <button type="button" class="primary-button" :disabled="busy" @click="$emit('retry')">
        {{ busy ? '重试中…' : '按原内容重试' }}
      </button>
    </footer>
  </div>
</template>

<style scoped>
.retry { display: grid; gap: 10px; margin-top: 8px; font-size: 14px; }
p { margin: 0; line-height: 1.5; color: var(--warning); }
a { color: var(--accent); }
footer { display: flex; gap: 10px; justify-content: flex-end; }
</style>
