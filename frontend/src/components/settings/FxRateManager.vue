<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useTemplateRef } from 'vue'
import { ApiError } from '@/api/client'
import { createFxRate, deleteFxRate, fetchFxRates } from '@/api/marketData'
import type { Paginated } from '@/types/pagination'
import type { FxRate } from '@/types/marketData'
import { shanghaiDate } from '@/utils/date'
import { fixedDecimal, scaled } from '@/utils/decimal'

const props = defineProps<{ disabled: boolean }>()
const emit = defineEmits<{ changed: [] }>()
const bases = ref(new Set([
  'USD', 'EUR', 'HKD', 'JPY', 'GBP',
  ...(Intl.supportedValuesOf?.('currency') ?? []).filter(code => code !== 'CNY'),
]))
const filter = ref('')
const page = ref(1)
const list = ref<Paginated<FxRate> | null>(null)
const loadError = ref('')
const loading = ref(false)
const writing = ref(false)
const locked = computed(() => props.disabled || writing.value || loading.value)
const editor = useTemplateRef('editor')
const selected = ref<FxRate | null>(null)
const deleting = ref(false)
const base = ref('USD')
const custom = ref('')
const date = ref('')
const rate = ref('')
const formError = ref('')
const notice = ref('')
const actionError = ref('')
let revision = 0
let active = true

async function load(target: number) {
  if (!active) return
  // 立即同步完成时，先前的翻页请求可能还未返回。
  const requestId = ++revision
  loading.value = true
  loadError.value = ''
  page.value = target
  try {
    const data = await fetchFxRates({
      page: String(target), page_size: '5',
      ...(filter.value && { base: filter.value, quote: 'CNY' }),
    })
    if (requestId !== revision) return
    for (const row of data.results) bases.value.add(row.base)
    list.value = data
  } catch (error) {
    if (requestId !== revision) return
    if (error instanceof ApiError && error.status === 404 && target > 1) {
      page.value = 1
      loadError.value = '汇率列表已变化，请重新加载首页。'
    } else {
      loadError.value = '汇率加载失败，请重试。'
    }
  } finally {
    if (requestId === revision) loading.value = false
  }
}

function refresh(target = page.value) {
  actionError.value = notice.value = ''
  return load(target)
}

async function open(row: FxRate | null = null, remove = false) {
  if (locked.value || (remove && row?.source !== 'manual')) return
  selected.value = row
  deleting.value = remove
  base.value = row?.base ?? (filter.value || 'USD')
  custom.value = ''
  date.value = row?.date ?? shanghaiDate()
  rate.value = row?.rate ?? ''
  actionError.value = notice.value = formError.value = ''
  await nextTick()
  editor.value?.showModal()
}

async function submit() {
  if (locked.value) return
  const row = selected.value
  const currency = base.value || custom.value.trim()
  const code = currency.toUpperCase()
  const value = scaled(rate.value.trim(), 6, 18)
  if (deleting.value) {
    if (row?.source !== 'manual') return
  } else if (!/^[a-zA-Z]{3}$/.test(currency) || code === 'CNY') {
    formError.value = '请输入三位外币代码，例如 USD。'
    return
  } else if (!date.value || date.value > shanghaiDate()) {
    formError.value = '请选择不晚于今天的日期。'
    return
  } else if (!value) {
    formError.value = '请输入大于零的汇率，整数最多 12 位，小数最多 6 位。'
    return
  }
  formError.value = ''
  writing.value = true
  let target = page.value
  try {
    if (deleting.value && row) {
      await deleteFxRate(row)
      notice.value = `已删除 ${row.date} 的 ${row.base}/${row.quote} 手工汇率。`
      if (list.value?.results.length === 1 && target > 1) target--
    } else if (value) {
      const saved = fixedDecimal(value, 6)
      await createFxRate({ date: date.value, base: code, quote: 'CNY', rate: saved })
      bases.value.add(code)
      notice.value = `已保存 ${date.value} 的 ${code}/CNY 手工汇率 ${saved}。`
      if (!row) target = 1
      if (filter.value) filter.value = code
    }
  } catch (error) {
    if (error instanceof ApiError && error.status < 500) {
      if (!deleting.value) {
        formError.value = error.message
        return
      }
      actionError.value = error.message
    } else {
      actionError.value = '未收到操作结果，请先核对汇率列表。'
    }
  } finally {
    writing.value = false
  }
  if (!active) return
  editor.value?.close()
  emit('changed')
  await load(target)
}

defineExpose({ refresh, writing, loading })
onMounted(() => load(1))
onBeforeUnmount(() => { active = false })
</script>

<template>
  <section class="fx-rates" aria-labelledby="rate-title">
    <header>
      <h4 id="rate-title">汇率记录</h4>
      <button type="button" class="ghost-button" :disabled="locked" @click="open()">手工填汇率</button>
    </header>
    <select v-model="filter" class="field__input" aria-label="筛选币种对" :disabled="locked" @change="refresh(1)">
      <option value="">全部币种对</option>
      <option v-for="code in bases" :key="code" :value="code">{{ code }}/CNY</option>
    </select>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="actionError" role="alert">{{ actionError }}</p>
    <p v-if="loading" role="status">正在加载汇率…</p>
    <p v-else-if="loadError" role="alert">
      {{ loadError }} <button type="button" class="ghost-button" @click="load(page)">重试</button>
    </p>
    <p v-else-if="!list?.count">暂无汇率记录</p>
    <template v-else>
      <table aria-label="汇率列表">
        <thead><tr><th>日期</th><th>币种对</th><th>汇率</th><th>来源</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="row in list.results" :key="row.date + row.base + row.quote">
            <td>{{ row.date }}</td>
            <td>{{ row.base }}/{{ row.quote }}</td>
            <td class="rate">{{ row.rate }}</td>
            <td><span :class="row.source">{{ row.source === 'manual' ? '手工' : '自动' }}</span></td>
            <td class="actions">
              <button type="button" :disabled="locked" @click="open(row)">{{ row.source === 'auto' ? '覆盖' : '修改' }}</button>
              <button v-if="row.source === 'manual'" class="danger" type="button" :disabled="locked" @click="open(row, true)">删除</button>
            </td>
          </tr>
        </tbody>
      </table>
      <nav v-if="list.previous || list.next" aria-label="汇率分页">
        <button type="button" class="ghost-button" :disabled="locked || !list.previous" @click="refresh(page - 1)">上一页</button>
        第 {{ page }} 页
        <button type="button" class="ghost-button" :disabled="locked || !list.next" @click="refresh(page + 1)">下一页</button>
      </nav>
    </template>
    <dialog ref="editor" aria-labelledby="rate-editor" @cancel="writing && $event.preventDefault()">
      <form @input="formError = ''" @submit.prevent="submit">
        <h3 id="rate-editor">{{ deleting ? '删除手工汇率' : '手工填汇率' }}</h3>
        <template v-if="deleting && selected">
          <p>确定删除 {{ selected.date }} 的 {{ selected.base }}/{{ selected.quote }} 汇率 {{ selected.rate }}？</p>
          <p>所有账本共享这条汇率。需要该日汇率时，同步会尝试重新拉取。</p>
        </template>
        <template v-else>
          <label class="field">币种对
            <select v-model="base" class="field__input" aria-label="币种对" :disabled="writing || !!selected">
              <option v-for="code in bases" :key="code" :value="code">{{ code }}/CNY</option>
              <option value="">其他外币/CNY</option>
            </select>
          </label>
          <label v-if="!base" class="field">外币代码
            <input v-model="custom" class="field__input" placeholder="三位字母" required :disabled="writing" />
          </label>
          <label class="field">日期
            <input v-model="date" class="field__input" type="date" min="0001-01-01" :max="shanghaiDate()"
                   required :disabled="writing || !!selected" />
          </label>
          <label class="field">汇率
            <input v-model="rate" class="field__input" inputmode="decimal" placeholder="最多 6 位小数" required :disabled="writing" />
          </label>
          <p>所有账本共享汇率。保存将替换同日同币种对的记录，自动同步不会覆盖手工值。</p>
          <p v-if="selected">当前汇率为 {{ selected.rate }}。</p>
          <p v-if="formError" role="alert">{{ formError }}</p>
        </template>
        <footer>
          <button type="button" class="ghost-button" :disabled="writing" @click="editor?.close()">取消</button>
          <button type="submit" class="primary-button" :class="{ danger: deleting }" :disabled="locked">
            {{ writing ? '提交中…' : deleting ? '确认删除' : '保存' }}
          </button>
        </footer>
      </form>
    </dialog>
  </section>
</template>

<style scoped>
.fx-rates { margin-top: 16px; font-variant-numeric: tabular-nums; font-size: 13px; container-type: inline-size; }
header, footer, nav { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
header { justify-content: space-between; margin-bottom: 8px; }
header, nav, .actions { padding-inline-end: 20px; }
h4 { margin: 0; font-size: 14px; color: var(--text-strong); }
.ghost-button, .fx-rates > select { padding: 8px 10px; font-size: 13px; }
.fx-rates > select {
  appearance: none;
  padding-right: 38px;
  background-image: var(--select-arrow);
  background-repeat: no-repeat;
  background-position: right 12px center;
}
@media (forced-colors: active) {
  .fx-rates > select { appearance: auto; background-image: none; }
}
p { color: var(--text-muted); margin: 10px 0 0; }
p[role="alert"], .actions .danger { color: var(--error); }
.notice { color: var(--ok); }
table { width: 100%; margin-top: 10px; border-spacing: 0; }
th, td { padding: 8px 4px; border-bottom: 1px solid var(--border); white-space: nowrap; text-align: left; }
th { color: var(--text-muted); background: var(--surface-muted); font-weight: 500; }
.rate { color: var(--text-strong); }
.manual { padding: 2px 4px; border-radius: 6px; background: var(--accent-soft); color: var(--accent); }
.actions { padding-block: 0; }
.actions button { border: 0; background: none; padding: 10px 5px; color: var(--accent); cursor: pointer; font: inherit; }
.actions button:disabled { opacity: .6; cursor: wait; }
nav { justify-content: center; margin-top: 12px; }
dialog {
  width: min(400px, calc(100% - 32px)); max-height: calc(100dvh - 32px); padding: 20px;
  border: 1px solid var(--border); border-radius: 16px; color: var(--text); background: var(--surface);
}
dialog::backdrop { background: rgb(15 23 42 / 45%); }
.field { margin-top: 10px; }
.field__input { min-width: 0; }
footer { justify-content: flex-end; margin-top: 16px; }
.primary-button.danger { background: var(--error); }
@media (max-width: 768px) {
  header, nav, .actions { padding-inline-end: 40px; }
}
@container (max-width: 480px) {
  table, tbody { display: block; }
  thead { position: absolute; clip-path: inset(100%); }
  tr {
    display: grid; grid-template-columns: 1fr auto auto; gap: 4px 10px; align-items: center;
    border-bottom: 1px solid var(--border); padding: 6px 0;
  }
  td { padding: 0; border: 0; }
  .rate { grid-area: 2 / 1 / 3 / 3; }
  .actions { grid-area: 2 / 3 / 3 / 4; }
}
@container (max-width: 300px) {
  .rate { grid-column: 1 / -1; }
  .actions { grid-area: 3 / 1 / 4 / -1; text-align: right; }
}
</style>
