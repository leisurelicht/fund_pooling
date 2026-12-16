<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useTemplateRef } from 'vue'
import { useRouter } from 'vue-router'
import { ApiError } from '@/api/client'
import { clearData, fetchDataStats } from '@/api/portfolio'
import { exportTransactions } from '@/api/transactions'
import { session } from '@/auth/session'
import { publishClearReceipt } from '@/stores/ledger'
import type { ClearResult } from '@/types/portfolio'
import { shanghaiDate } from '@/utils/date'
import DataCounts from './DataCounts.vue'

const props = defineProps<{ sourcePending?: boolean }>()
defineEmits<{ recalculate: [] }>()
const router = useRouter()
const owner = session.user
const modal = useTemplateRef('modal')
const exporting = ref(false)
const exportError = ref('')
const preview = ref<ClearResult | null>(null)
const loading = ref(false)
const submitting = ref(false)
const error = ref('')
const confirmText = ref('')
let version = 0
let active = true
onBeforeUnmount(() => { active = false })

async function download() {
  if (!owner || owner !== session.user || exporting.value) return
  exportError.value = ''
  exporting.value = true
  try {
    const csv = await exportTransactions(owner.id)
    if (!active || owner !== session.user) return
    const link = document.createElement('a')
    link.download = `transactions_${shanghaiDate()}.csv`
    link.href = URL.createObjectURL(csv)
    try {
      link.click()
    } finally {
      // 浏览器异步消费下载链接，等到下一轮事件再释放。
      setTimeout(() => URL.revokeObjectURL(link.href), 0)
    }
  } catch (err) {
    exportError.value = err instanceof Error && !(err instanceof TypeError)
      ? err.message : '导出失败，请检查网络后重试。'
  } finally {
    exporting.value = false
  }
}

async function loadPreview() {
  if (!owner || owner !== session.user || loading.value || submitting.value || props.sourcePending) return
  const attempt = ++version
  preview.value = null
  error.value = confirmText.value = ''
  loading.value = true
  try {
    const data = await fetchDataStats()
    if (attempt !== version || !active || owner !== session.user) return
    if (data.user_id !== owner.id) {
      error.value = '当前登录账号已变化，请刷新页面后再操作。'
      return
    }
    if (![data.transactions, data.sip_plans, data.channels, data.snapshots, data.sync_states]
      .every(count => Number.isSafeInteger(count) && count >= 0)) {
      error.value = '未收到完整的账本统计，请重试。'
      return
    }
    preview.value = data
  } catch (err) {
    if (attempt === version) error.value = err instanceof ApiError ? err.message : '无法读取账本统计，请重试。'
  } finally {
    if (attempt === version) loading.value = false
  }
}

function openClear() {
  if (props.sourcePending || exporting.value) return
  modal.value?.showModal()
  void loadPreview()
}

function cancel() {
  if (submitting.value) return
  version++
  loading.value = false
  preview.value = null
  confirmText.value = ''
  modal.value?.close()
}

const canClear = computed(() => !!owner && owner === session.user && preview.value?.user_id === owner.id
  && !props.sourcePending && !submitting.value && confirmText.value === '确认删除')

async function submit() {
  if (!owner || !canClear.value) return
  submitting.value = true
  let result: ClearResult
  try {
    // 另一标签页可能已切换账号，后端也会在删除前核对预览账本。
    result = await clearData({ confirm_text: confirmText.value, user_id: owner.id })
    if (result.user_id !== owner.id) throw new Error()
  } catch (err) {
    submitting.value = false
    confirmText.value = ''
    preview.value = null
    error.value = err instanceof ApiError && err.status < 500
      ? err.message : '未收到清空结果。请重新读取账本统计，核对后再操作。'
    return
  }
  if (owner !== session.user) return
  publishClearReceipt(owner, result)
  if (!active) return
  try {
    await router.replace({ name: 'home' })
  } catch {
    // 已经清空，路由加载失败时也不可再提交。
    if (active && owner === session.user) window.location.replace(router.resolve({ name: 'home' }).href)
  }
}
</script>

<template>
  <section class="panel data-actions" aria-labelledby="data-title">
    <h3 id="data-title">数据管理</h3>
    <div class="actions">
      <button type="button" class="ghost-button" aria-describedby="csv-note" :disabled="exporting" @click="download">
        {{ exporting ? '导出中…' : '导出数据' }}
      </button>
      <span id="csv-note">
        下载本账本全部交易流水（CSV）<br />
        分次赎回的已确认净款按原币合计。成交汇率不同时，fx_rate 列按回单列出明细。
      </span>
    </div>
    <p v-if="exportError" role="alert">{{ exportError }}</p>
    <div class="actions">
      <button type="button" class="ghost-button" @click="$emit('recalculate')">重算快照</button>
      <span>按日期重新计算持仓和收益</span>
    </div>
    <div class="actions">
      <button type="button" class="ghost-button danger" :disabled="exporting || sourcePending" @click="openClear">清空所有数据</button>
      <span>{{ sourcePending ? '请等待数据源操作完成' : '仅清空本账本，操作不可恢复' }}</span>
    </div>
    <dialog ref="modal" aria-labelledby="clear-title" @cancel.prevent="cancel">
      <h3 id="clear-title">清空所有数据</h3>
      <p>将删除本账本的以下数据</p>
      <DataCounts v-if="preview" role="status" :counts="preview" />
      <p v-else>交易（含转移）、定投计划、个人渠道、快照和行情同步记录。</p>
      <p>将移除本账本添加的预置渠道、个人别名和私有渠道。系统预置目录会保留。</p>
      <p>保留资产字典及全部价格、汇率（含手工录入）。外观和数据源开关也会保留。</p>
      <p v-if="loading" role="status">正在读取账本统计…</p>
      <p v-if="error" role="alert">
        {{ error }}
        <button type="button" class="ghost-button" @click="loadPreview">重试</button>
      </p>
      <label class="field">
        <strong>此操作不可恢复。请输入「确认删除」</strong>
        <input v-model="confirmText" class="field__input" placeholder="请输入『确认删除』"
               :disabled="!preview || submitting" autocomplete="off" />
      </label>
      <footer>
        <button type="button" class="ghost-button" autofocus :disabled="submitting" @click="cancel">取消</button>
        <button type="button" class="primary-button danger" :disabled="!canClear" @click="submit">
          {{ submitting ? '清空中…' : '清空' }}
        </button>
      </footer>
    </dialog>
  </section>
</template>

<style scoped>
.data-actions { min-width: 0; font-size: 14px; overflow-wrap: anywhere; }
.actions, footer { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.actions { padding: 12px 20px 12px 0; }
.actions + .actions { border-top: 1px solid var(--border); }
.actions span { font-size: 13px; color: var(--text-muted); }
#csv-note { flex: 1 1 220px; }
.actions button { min-width: 116px; min-height: 40px; }
strong, [role="alert"], .actions .danger { color: var(--error); }
.actions .danger { border-color: currentColor; }
.actions .danger:hover:not(:disabled) { color: var(--error); background: var(--error-soft); }
dialog {
  width: min(440px, calc(100% - 32px)); max-height: calc(100dvh - 32px); padding: 20px;
  border: 1px solid var(--border); border-radius: 16px; color: var(--text); background: var(--surface);
}
dialog::backdrop { background: rgb(15 23 42 / 45%); }
.field__input { min-width: 0; }
footer { justify-content: flex-end; margin-top: 18px; }
.primary-button.danger { background: var(--error); }
</style>
