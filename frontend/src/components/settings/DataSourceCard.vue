<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue'
import { ApiError } from '@/api/client'
import { fetchSyncStatus, syncQuotes } from '@/api/quoteSync'
import { snapshotRevision, trackQuoteWrite } from '@/composables/useSnapshotRebuild'
import { preferences } from '@/stores/preferences'
import type { QuoteSyncResult, QuoteSyncState } from '@/types/quoteSync'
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

const syncState = ref<QuoteSyncState | null>(null)
const settings = computed(() => {
  const account = preferences.value
  return account?.value && !account.loadFailed && syncState.value
    ? { ...account.value, ...syncState.value } : null
})
const result = ref<QuoteSyncResult | null>(null)
const busy = ref<Source | 'sync' | 'load' | null>(null)
const actionError = ref('')
const statusFailed = ref(false)
const loadError = computed(() => statusFailed.value || preferences.value?.loadFailed)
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
  const account = preferences.value
  if (!active || !account) return
  statusFailed.value = false
  try {
    const [status] = await Promise.all([
      fetchSyncStatus(account.userId),
      (!account.value || account.loadFailed) && account.refresh(),
    ])
    if (active && preferences.value === account) syncState.value = status
  } catch {
    // 读取失败后禁止基于过期状态再次同步。重试只发 GET。
    syncState.value = null
    statusFailed.value = true
  }
}

async function perform(action: Source | 'sync' | 'load') {
  const account = preferences.value
  if (!account || busy.value || (action !== 'load' && (rates.value?.writing || account.saving))) return
  busy.value = action
  try {
    const current = settings.value
    if (action === 'load' || !current) return await load()
    actionError.value = ''
    result.value = null
    if (action === 'sync') {
      result.value = await trackQuoteWrite(syncQuotes(account.userId))
      await Promise.all([load(), rates.value?.refresh()])
    } else {
      await account.save(action === 'price'
        ? { price_sync_enabled: !current.price_sync_enabled }
        : { fx_sync_enabled: !current.fx_sync_enabled })
    }
  } catch (error) {
    actionError.value = error instanceof ApiError && error.status < 500
      ? error.message : action === 'sync' ? '未收到同步结果，请核对数据源状态。' : '未收到保存结果，请核对开关状态。'
    // 偏好保存失败由共享状态读回。任务回执中断时只核对结果和汇率。
    if (action === 'sync') await Promise.all([load(), rates.value?.refresh()])
  } finally {
    busy.value = null
  }
}

onMounted(() => perform('load'))
let loadedRevision = snapshotRevision.value
watch([snapshotRevision, busy, () => rates.value?.writing], ([revision, action, writing]) => {
  if (action || writing || loadedRevision === revision) return
  loadedRevision = revision
  void perform('load')
  void rates.value?.refresh()
})
onBeforeUnmount(() => { active = false })
// 清空账本前等待本轮数据源操作结束，避免预览与执行期间发起新任务。
defineExpose({ busy, loading: computed(() => busy.value === 'load' || !!rates.value?.loading) })
</script>

<template>
  <section class="panel sources" aria-labelledby="source-title">
    <header>
      <h3 id="source-title">数据源</h3>
      <button type="button" class="ghost-button" :disabled="!!busy || !settings || preferences?.saving || rates?.writing" @click="perform('sync')">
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
        <p v-if="row.key === 'price' && !settings?.has_price_targets">暂无持仓，无需同步</p>
        <p v-else>{{ row.updated ? '更新至 ' + row.updated : '从未同步' }}</p>
        <p v-if="row.key === 'fx' && !row.updated" class="warning">缺少可用汇率时，外币资产无法折算</p>
      </div>
      <button type="button" role="switch" :aria-label="row.label" :aria-checked="row.enabled"
              :disabled="!!busy || preferences?.saving || rates?.writing" @click="perform(row.key)"></button>
    </div>
    <p v-if="settings && !settings.price_sync_enabled && !settings.fx_sync_enabled" class="note">
      同步已关闭，仅使用已有数据和手工录入的数据。
    </p>
    <p v-else-if="settings" class="note">补算快照时会自动从已开启的数据源补取历史行情。未能补齐的行情会在下次同步时重试。</p>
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
@media (max-width: 768px) {
  header, .source { padding-inline-end: 40px; }
}
</style>
