<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { inclusiveDays, shanghaiDate } from '@/utils/date'
import { recalculateSnapshots } from '@/api/snapshots'
import { session } from '@/auth/session'
import { snapshotsRecalculated } from '@/composables/useSnapshotRebuild'
import type { RecalculateResult, SnapshotRange } from '@/types/snapshots'

const props = defineProps<{ initialRange?: SnapshotRange }>()
const emit = defineEmits<{ close: [] }>()
const dayMs = 86_400_000
const today = shanghaiDate()
const range = reactive<SnapshotRange>(props.initialRange ? { ...props.initialRange } : {
  from_date: new Date(Date.parse(today) - 30 * dayMs).toISOString().slice(0, 10),
  to_date: today,
})
const days = computed(() => inclusiveDays(range.from_date, range.to_date))
const rangeError = computed(() => {
  if (!Number.isFinite(days.value)) return '请选择开始和结束日期'
  if (days.value < 1) return '结束日期不能早于开始日期'
  if (days.value > 365) return '重算区间最多包含 365 天（含首尾）'
  if (range.to_date > today) return '结束日期不能晚于今天'
  return ''
})
const dialog = ref<HTMLDialogElement | null>(null)
const confirming = ref(false)
const busy = ref(false)
const error = ref('')
const result = ref<RecalculateResult | null>(null)
onMounted(() => dialog.value?.showModal())

async function submit() {
  if (busy.value || rangeError.value || !confirming.value) return
  busy.value = true
  error.value = ''
  const owner = session.user
  try {
    result.value = await recalculateSnapshots({ ...range })
    if (owner === session.user) snapshotsRecalculated()
  } catch (err) {
    error.value = err instanceof Error ? err.message : '重算失败，请重试'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <dialog ref="dialog" aria-labelledby="recalculate-title" @cancel.prevent="!busy && emit('close')">
    <h2 id="recalculate-title">重算快照</h2>
    <template v-if="result">
      <p role="status">共 {{ result.total }} 天，重算了 {{ result.recalculated.length }} 天，跳过了 {{ result.skipped.length }} 天。</p>
      <ul v-if="result.skipped.length">
        <li v-for="item in result.skipped" :key="item.date">{{ item.date }} · {{ item.reason }}</li>
      </ul>
      <footer><button class="ghost-button" type="button" @click="emit('close')">关闭</button></footer>
    </template>
    <template v-else-if="confirming">
      <p>{{ range.from_date }} 至 {{ range.to_date }}，共 {{ days }} 天</p>
      <p>按最新流水和行情逐日重算持仓和收益，补齐缺失日期并覆盖区间内已有的快照。后续使用该区间作基准的日收益也会更新。</p>
      <p>如缺少净值或汇率，后台会立即从已开启的数据源补取。行情到达后自动更新收益，关闭窗口不影响补算。</p>
      <p v-if="range.to_date === today">上海时间 23:50 前生成的当日试算结果会在日终结算时按最新流水更新。</p>
      <p v-if="error" role="alert" class="alert">{{ error }}</p>
      <footer>
        <button class="ghost-button" type="button" :disabled="busy" @click="confirming = false; error = ''">返回修改</button>
        <button class="primary-button" type="button" :disabled="busy" @click="submit">
          {{ busy ? '重算中…' : '确认重算' }}
        </button>
      </footer>
    </template>
    <form v-else @submit.prevent="!rangeError && (confirming = true)">
      <div class="dates">
        <label>开始日期<input v-model="range.from_date" type="date" :max="today" required /></label>
        <label>结束日期<input v-model="range.to_date" type="date" :max="today" required /></label>
      </div>
      <p v-if="rangeError" role="alert" class="alert">{{ rangeError }}</p>
      <footer>
        <button class="ghost-button" type="button" @click="emit('close')">取消</button>
        <button class="primary-button" type="submit" :disabled="!!rangeError">开始重算</button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
dialog {
  width: min(440px, calc(100% - 32px));
  max-height: calc(100dvh - 32px);
  padding: 24px;
  overflow: auto;
  border: 1px solid var(--border);
  border-radius: 16px;
  color: var(--text-strong);
  background: var(--surface);
}
dialog::backdrop { background: rgb(15 23 42 / 45%); }
h2 { margin: 0 0 18px; font-size: 20px; }
p, li { font-size: 14px; line-height: 1.6; }
.dates, footer { display: flex; flex-wrap: wrap; gap: 12px; }
label { flex: 1 1 10rem; min-width: 0; display: grid; gap: 6px; font-size: 14px; }
input {
  min-width: 0;
  padding: 8px;
  font: inherit;
  color: inherit;
  border: 1px solid var(--border-strong);
  border-radius: 8px;
  background: var(--surface);
}
.alert { margin-top: 12px; }
footer { justify-content: flex-end; margin-top: 20px; }
</style>
