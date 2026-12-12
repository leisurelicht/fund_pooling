<script setup lang="ts">
import { reactive, ref } from 'vue'
import { ApiError } from '@/api/client'
import { createAsset } from '@/api/portfolio'
import type { Asset, AssetType, Currency, Market } from '@/types/portfolio'

const props = defineProps<{ term: string }>()
const emit = defineEmits<{ created: [asset: Asset]; existing: [code: string]; cancel: [] }>()
const looksLikeCode = /^[A-Za-z0-9.]{1,8}$/.test(props.term)
const fields = reactive({
  code: looksLikeCode ? props.term : '', name: looksLikeCode ? '' : props.term,
  type: '' as AssetType | '', currency: '' as Currency | '', market: '' as Market | '',
  is_listed: false,
})
const typeNames: Record<AssetType, string> = {
  stock: '股票型', mix: '混合型', bond: '债券型', index: '指数型',
  qdii: 'QDII', fof: 'FOF', money: '货币型', other: '其他',
}
const busy = ref(false)
const error = ref('')
async function save() {
  if (busy.value) return
  if (!fields.code.trim() || !fields.name.trim() || !fields.type || !fields.currency || !fields.market) {
    error.value = '请填写资产代码、名称，并选择类型、币种及标的市场。'
    return
  }
  busy.value = true
  error.value = ''
  try {
    const asset = await createAsset({ ...fields, code: fields.code.trim(), name: fields.name.trim() })
    emit('created', asset)
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) emit('existing', fields.code.trim())
    else error.value = err instanceof Error ? err.message : '资产创建失败，请重试。'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <fieldset class="create-asset" :disabled="busy" @keydown.enter.prevent="save">
    <legend>新建资产</legend>
    <label>资产代码<input v-model.trim="fields.code" maxlength="8" /></label>
    <label>资产名称<input v-model.trim="fields.name" maxlength="128" /></label>
    <label for="new-asset-type">资产类型</label>
    <select id="new-asset-type" v-model="fields.type">
      <option value="" disabled>选择类型</option>
      <option v-for="(label, value) in typeNames" :key="value" :value="value">{{ label }}</option>
    </select>
    <label for="new-asset-currency">计价币种</label>
    <select id="new-asset-currency" v-model="fields.currency">
      <option value="" disabled>选择币种</option><option>CNY</option><option>USD</option>
    </select>
    <label for="new-asset-market">标的市场</label>
    <select id="new-asset-market" v-model="fields.market">
      <option value="" disabled>选择市场</option><option value="CN">中国</option><option value="US">美国</option>
    </select>
    <label><input v-model="fields.is_listed" type="checkbox" />有场内交易</label>
    <p v-if="error" role="alert">{{ error }}</p>
    <div>
      <button type="button" @click="emit('cancel')">取消新建</button>
      <button type="button" @click="save">{{ busy ? '正在创建…' : '创建并选用' }}</button>
    </div>
  </fieldset>
</template>

<style scoped>
.create-asset { display: grid; gap: 6px; padding: 12px; border: 1px solid var(--border); border-radius: 8px; }
label { display: grid; gap: 4px; }
label:has([type=checkbox]) { display: flex; align-items: center; }
input, select, button { font: inherit; color: var(--text); }
input:not([type=checkbox]), select { padding: 6px; min-width: 0; border: 1px solid var(--border); border-radius: 4px; background: var(--surface); }
button { margin-right: 6px; }
</style>
