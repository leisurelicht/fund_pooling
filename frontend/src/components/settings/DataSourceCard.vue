<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useTemplateRef } from 'vue'
import { ApiError } from '@/api/client'
import { fetchSettings, syncPrices, updateSettings } from '@/api/portfolio'
import type { SyncResult, UserSettings } from '@/types/portfolio'
import FxRateManager from './FxRateManager.vue'

const sources = [
  { key: 'price', label: '价格同步' },
  { key: 'fx', label: '汇率同步' },
] as const
type Source = typeof sources[number]['key']
const kindLabel = { nav: '单位净值', close: '收盘价', fx: '汇率' }
const shanghaiTime = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit',
})

const settings = ref<UserSettings | null>(null)
const result = ref<SyncResult | null>(null)
const busy = ref<Source | 'sync' | 'load' | null>(null)
const actionError = ref('')
const loadError = ref(false)
const rates = useTemplateRef('rates')
let active = true

const failures = computed(() => settings.value?.last_sync_failures ?? [])
const rows = computed(() => {
  const current = settings.value
  if (!current) return []
  const latest = { price: '', fx: '' }
  // 同一资产可能缺多天报价，按来源分别标出最近的缺数日期。
  for (const failure of failures.value) {
    const key = failure.kind === 'fx' ? 'fx' : 'price'
    if (failure.date > latest[key]) latest[key] = failure.date
  }
  return sources.map(({ key, label }) => {
    const time = current[`${key}_synced_at`]
    return {
      key, label, enabled: current[`${key}_sync_enabled`], failedOn: latest[key],
      updated: time ? shanghaiTime.format(new Date(time)) : null,
    }
  })
})

async function load() {
  if (!active) return
  loadError.value = false
  try {
    settings.value = await fetchSettings()
  } catch {
    // 不在过期状态上再次切换开关或发起同步。重试只重读设置。
    settings.value = null
    loadError.value = true
  }
}

async function perform(action: Source | 'sync' | 'load') {
  if (busy.value || (action !== 'load' && rates.value?.writing)) return
  busy.value = action
  try {
    const current = settings.value
    if (action === 'load' || !current) return await load()
    actionError.value = ''
    result.value = null
    if (action === 'sync') {
      result.value = await syncPrices()
      await Promise.all([load(), rates.value?.refresh()])
    } else {
      settings.value = await updateSettings(action === 'price'
        ? { price_sync_enabled: !current.price_sync_enabled }
        : { fx_sync_enabled: !current.fx_sync_enabled })
    }
  } catch (error) {
    actionError.value = error instanceof ApiError && error.status < 500
      ? error.message : action === 'sync' ? '未收到同步结果，请核对数据源状态。' : '未收到保存结果，请核对开关状态。'
    await Promise.all([load(), action === 'sync' && rates.value?.refresh()])
  } finally {
    busy.value = null
  }
}

onMounted(() => perform('load'))
onBeforeUnmount(() => { active = false })
// 同步或保存之后会重读设置。清空账本前先等本轮结束，避免在删除后重新创建设置。
defineExpose({ busy })
</script>

<template>
  <section class="panel sources" aria-labelledby="source-title">
    <header>
      <h3 id="source-title">数据源</h3>
      <button type="button" class="ghost-button" :disabled="!!busy || !settings || rates?.writing" @click="perform('sync')">
        {{ busy === 'sync' ? '同步中…' : '立即同步' }}
      </button>
    </header>
    <p v-if="busy === 'load'" role="status">正在加载数据源…</p>
    <p v-if="actionError" role="alert">{{ actionError }}</p>
    <p v-if="loadError" role="alert">
      数据源设置加载失败。<button type="button" class="ghost-button" @click="perform('load')">重试</button>
    </p>
    <div v-for="row in rows" :key="row.key" class="source">
      <div>
        <strong>{{ row.label }}</strong>
        <span v-if="busy === row.key" role="status">保存中…</span>
        <p v-if="row.failedOn" class="warning">同步失败（{{ row.failedOn }}）</p>
        <p>{{ row.updated ? '更新至 ' + row.updated : '从未同步' }}</p>
        <p v-if="row.key === 'fx' && !row.updated" class="warning">缺少可用汇率时，外币资产无法折算</p>
      </div>
      <button type="button" role="switch" :aria-label="row.label" :aria-checked="row.enabled"
              :disabled="!!busy || rates?.writing" @click="perform(row.key)"></button>
    </div>
    <p v-if="settings && !settings.price_sync_enabled && !settings.fx_sync_enabled" class="note">
      同步已关闭，仅使用已有数据和手工录入的数据。
    </p>
    <div v-if="result" class="result" role="status">
      <div>价格成功 {{ result.price.success }} 只 / 失败 {{ result.price.failed }} 只</div>
      <div>汇率成功 {{ result.fx.success }} 对 / 失败 {{ result.fx.failed }} 对</div>
    </div>
    <div v-if="failures.length" class="failures">
      <strong>最近同步失败 {{ failures.length }} 项</strong>
      <ul aria-label="同步失败清单">
        <li v-for="row in failures" :key="JSON.stringify([row.code, row.kind, row.date])">
          <strong>{{ row.code }}</strong> · {{ kindLabel[row.kind] }} · {{ row.date }}
          <p>{{ row.reason }}</p>
        </li>
      </ul>
    </div>
    <FxRateManager ref="rates" :disabled="!!busy" @changed="perform('load')" />
  </section>
</template>

<style scoped>
.sources { min-width: 0; font-size: 14px; overflow-wrap: anywhere; }
/* 右侧操作避开全局「记一笔」，首屏尚未滚动时也能切换。 */
header, .source {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding-inline-end: 20px;
}
header h3, p { margin: 0; }
.source { border-bottom: 1px solid var(--border); padding-block: 12px; }
strong { color: var(--text-strong); font-weight: 600; }
span, p { color: var(--text-muted); font-size: 13px; }
span { margin-left: 8px; }
[role="alert"], [role="status"], .note, .failures { margin-top: 12px; }
[role="alert"] { color: var(--error); }
.warning, .failures > strong { color: var(--warning); }
.result { padding: 10px 12px; border-radius: 10px; background: var(--surface-muted); }
ul { list-style: none; margin: 4px 0 0; padding: 0; max-height: 20rem; overflow-y: auto; }
li { padding: 8px 0; font-size: 13px; }
li + li { border-top: 1px solid var(--border); }
[role="switch"] {
  flex: none; width: 44px; height: 44px; padding: 0; border: 0; border-radius: 12px;
  background: transparent; cursor: pointer; position: relative;
}
[role="switch"]::before, [role="switch"]::after {
  content: ''; position: absolute; border-radius: 12px;
}
[role="switch"]::before { inset: 10px 2px; background: var(--text-muted); }
[role="switch"]::after { top: 12px; left: 4px; width: 20px; height: 20px; background: white; }
[aria-checked="true"]::before { background: var(--accent); }
[aria-checked="true"]::after { transform: translateX(16px); }
[role="switch"]:disabled { cursor: wait; opacity: 0.6; }
@media (max-width: 768px) {
  header, .source { padding-inline-end: 40px; }
}
</style>
