<script setup lang="ts">
import { computed, nextTick, ref, useTemplateRef, watch } from 'vue'
import { useAssetPriceList } from '@/composables/useAssetPrices'
import type { AssetPrice, PriceKind } from '@/types/marketData'
import type { AssetDetail } from '@/types/portfolio'
import { shanghaiDate } from '@/utils/date'
import { fixedDecimal, scaled } from '@/utils/decimal'
import { unitPrice } from '@/utils/numberDisplay'

const props = defineProps<{ asset: AssetDetail }>()
const kinds = { nav: '净值', close: '收盘价', iopv: 'IOPV' }
const { rows, through, interval, loading, error, retry, createPrice, deletePrice } =
  useAssetPriceList(() => props.asset)
const modal = useTemplateRef('modal')
const table = useTemplateRef('table')
const deleting = ref<AssetPrice | null>(null)
const date = ref('')
const kind = ref<PriceKind>('nav')
const price = ref('')
const busy = ref(false)
const formError = ref('')
const notice = ref('')
const savedKey = ref('')
const existing = computed(() => rows.value.find(row => row.date === date.value && row.kind === kind.value))

watch([table, savedKey], ([container, key]) => {
  if (!container || !key) return
  const row = container.querySelector('tr.saved')
  if (row) container.scrollTop = row.getBoundingClientRect().top - container.getBoundingClientRect().top
    + container.scrollTop - container.clientHeight / 2
}, { flush: 'post' })

function setThrough(event: Event) {
  const input = event.target as HTMLInputElement
  if (!input.validity.valid || !input.value) {
    input.value = through.value
    return
  }
  through.value = input.value
  savedKey.value = notice.value = ''
}

async function open(row: AssetPrice | null = null) {
  deleting.value = row
  date.value = through.value
  kind.value = 'nav'
  price.value = ''
  savedKey.value = notice.value = formError.value = ''
  await nextTick()
  modal.value?.showModal()
}

async function save() {
  if (busy.value) return
  const row = deleting.value
  const value = scaled(price.value.trim(), 4, 12)
  if (!row && !value) {
    formError.value = '请输入大于零的价格，整数最多 8 位，小数最多 4 位。'
    return
  }
  formError.value = ''
  busy.value = true
  try {
    if (row) {
      await deletePrice(row)
      notice.value = `已删除 ${row.date} 的${kinds[row.kind]}`
    } else if (value) {
      const saved = fixedDecimal(value, 4)
      await createPrice({ date: date.value, kind: kind.value, price: saved })
      savedKey.value = date.value + kind.value
      notice.value = `已保存 ${date.value} 的${kinds[kind.value]} ${unitPrice(saved, props.asset.currency)}`
    }
    modal.value?.close()
  } catch (e) {
    formError.value = e instanceof Error ? e.message : '价格操作失败，请重试。'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="price-list" aria-labelledby="price-list">
    <header>
      <h2 id="price-list">最近价格</h2>
      <button type="button" class="primary-button" @click="open()">填写价格</button>
    </header>
    <div class="window">
      <label>截至 <input type="date" required min="0001-01-01" :max="shanghaiDate()"
                       :value="through" @change="setThrough" /></label>
      <span>从 {{ interval.from }} 起</span>
      <button v-if="through !== shanghaiDate()" type="button" class="ghost-button"
              @click="through = shanghaiDate(); savedKey = notice = ''">回到今天</button>
    </div>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="loading" class="empty" role="status">正在读取价格记录…</p>
    <p v-else-if="error" class="empty" role="alert">
      {{ error }} <button class="ghost-button" type="button" @click="retry">重试</button>
    </p>
    <p v-else-if="!rows.length" class="empty">暂无价格记录</p>
    <div v-else ref="table" class="records">
      <table aria-label="价格记录">
        <thead><tr><th>日期</th><th>类型</th><th class="number">价格（{{ asset.currency }}）</th><th>来源</th><th /></tr></thead>
        <tbody>
          <tr v-for="row in rows" :key="row.date + row.kind" :class="{ saved: savedKey === row.date + row.kind }">
            <td><time :datetime="row.date">{{ row.date }}</time></td>
            <td><span class="kind">{{ kinds[row.kind] }}</span></td>
            <td class="number">{{ row.price }}<span class="currency"> {{ asset.currency }}</span></td>
            <td><span class="source" :class="row.source">{{ row.source === 'manual' ? '手工' : '自动' }}</span></td>
            <td class="action">
              <button v-if="row.source === 'manual'" type="button"
                      :aria-label="`删除 ${row.date} ${kinds[row.kind]}`"
                      title="删除手工价格" @click="open(row)">×</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <dialog ref="modal" aria-labelledby="price-dialog-title" @cancel="busy && $event.preventDefault()">
      <form @submit.prevent="save">
        <h2 id="price-dialog-title">{{ deleting ? '删除手工价格' : '填写价格' }}</h2>
        <p class="asset">{{ asset.name }} · {{ asset.code }}</p>
        <template v-if="deleting">
          <p>确定删除 {{ deleting.date }} 的{{ kinds[deleting.kind] }} {{ unitPrice(deleting.price, asset.currency) }}？</p>
          <p>所有账本共享这条价格。<template v-if="deleting.kind !== 'iopv'">删除后会自动重算受影响的历史快照和收益。开启价格同步后会尝试补齐缺口。</template></p>
        </template>
        <template v-else>
          <label class="field">日期
            <input v-model="date" type="date" class="field__input" min="0001-01-01"
                   :max="shanghaiDate()" required :disabled="busy" />
          </label>
          <label class="field">价格类型
            <select v-model="kind" class="field__input" :disabled="busy || !asset.is_listed">
              <option value="nav">净值</option>
              <option v-if="asset.is_listed" value="close">收盘价</option>
              <option v-if="asset.is_listed" value="iopv">IOPV</option>
            </select>
          </label>
          <label class="field">价格（{{ asset.currency }}）
            <input v-model="price" class="field__input" inputmode="decimal" :disabled="busy"
                   placeholder="最多 4 位小数" required />
          </label>
          <p>所有账本共享价格。保存后将替换同日同类型的记录。<template v-if="existing">当前价格为 {{ existing.price }}。</template></p>
          <p v-if="kind !== 'iopv'">价格变动后会自动重算受影响的历史快照和收益，交易记录保持不变。</p>
        </template>
        <p v-if="formError" role="alert" class="alert">{{ formError }}</p>
        <footer>
          <button class="ghost-button" type="button" :disabled="busy" @click="modal?.close()">取消</button>
          <button class="primary-button" :class="{ danger: deleting }" type="submit" :disabled="busy">
            {{ busy ? '提交中…' : deleting ? '确认删除' : '保存' }}
          </button>
        </footer>
      </form>
    </dialog>
  </section>
</template>

<style scoped>
.price-list { min-width: 0; font-size: 14px; font-variant-numeric: tabular-nums; }
header, footer, .window, .window label { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
header { justify-content: space-between; }
h2, p { margin: 0; }
h2 { color: var(--text-strong); font-size: 18px; }
.window { margin: 12px 0; font-size: 13px; color: var(--text-muted); }
.window input { padding: 4px 8px; background: var(--surface); color: var(--text-strong); border: 1px solid var(--border); border-radius: 6px; font: inherit; }
.window .ghost-button { padding: 5px 10px; }
.notice { margin-bottom: 8px; color: var(--ok); }
.empty { text-align: center; color: var(--text-muted); padding: 20px 0; }
.records { max-height: 320px; overflow: auto; }
table { width: 100%; border-spacing: 0; font-size: 13px; }
th, td { text-align: left; padding: 8px; border-bottom: 1px solid var(--border); white-space: nowrap; }
th { position: sticky; top: 0; background: var(--surface-muted); color: var(--text-muted); font-weight: 500; }
.number { text-align: right; }
td.number { color: var(--text-strong); font-size: 14px; }
.currency { display: none; }
.saved { background: var(--accent-soft); }
.kind, .source { display: inline-block; white-space: nowrap; font-size: 12px; padding: 1px 7px; }
.kind { border: 1px solid var(--border); border-radius: 6px; }
.source { border-radius: 99px; background: var(--surface-muted); color: var(--text-muted); }
.manual { color: var(--accent); background: var(--accent-soft); }
.action { width: 36px; padding: 0; text-align: center; }
.action button { width: 32px; height: 32px; border: 0; border-radius: 8px; cursor: pointer; background: none; color: var(--text-muted); font-size: 20px; }
.action button:hover { background: var(--error-soft); color: var(--error); }
dialog { width: min(400px, calc(100% - 32px)); max-height: calc(100dvh - 32px); overflow: auto; border: 1px solid var(--border); border-radius: 14px; padding: 20px; background: var(--surface); color: var(--text); }
dialog::backdrop { background: rgb(15 23 42 / 45%); }
form { display: grid; gap: 14px; }
form > *, .field__input { min-width: 0; }
form p { font-size: 13px; overflow-wrap: anywhere; }
.asset { margin-top: -10px; color: var(--text-muted); }
footer { justify-content: flex-end; }
.danger { background: #b91c1c; }
@media (max-width: 640px) {
  thead { position: absolute; clip-path: inset(100%); }
  table, tbody { display: block; }
  tr { display: grid; grid-template-columns: 1fr auto 32px; gap: 4px 6px; padding: 8px 0; align-items: center; border-bottom: 1px solid var(--border); }
  td { padding: 0; border: 0; }
  td.number { text-align: left; }
  .currency { display: inline-block; margin-inline-start: 4px; font-size: 12px; }
  .action { width: auto; grid-column: 3; grid-row: 1 / 3; }
}
@media (max-width: 375px) {
  .kind, .source { padding-inline: 4px; }
  td.number { font-size: 13px; }
  .currency { display: block; margin: 0; }
}
</style>
