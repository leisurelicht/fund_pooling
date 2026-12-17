<script setup lang="ts">
import { computed, ref, useTemplateRef } from 'vue'
import { shanghaiDate } from '@/utils/date'

const props = defineProps<{ from?: string; to?: string }>()
const emit = defineEmits<{ change: [from: string, to: string] }>()
const dialog = useTemplateRef('dialog')
const today = ref(shanghaiDate())
const month = ref(today.value.slice(0, 7))
const start = ref('')
const end = ref('')
const rangeStart = computed(() => start.value || props.from || props.to)
const rangeEnd = computed(() => start.value ? end.value || start.value : props.to || props.from)

function label(from?: string, to?: string) {
  if (from && to) return from === to ? from : `${from} 至 ${to}`
  if (from) return `${from} 起`
  return to ? `截至 ${to}` : '全部日期'
}

function open() {
  today.value = shanghaiDate()
  const initial = props.from || props.to || today.value
  month.value = /^\d{4}-(0[1-9]|1[0-2])-\d{2}$/.test(initial) ? initial.slice(0, 7) : today.value.slice(0, 7)
  start.value = ''
  end.value = ''
  dialog.value?.showModal()
}

// 只计算日历上的自然日，避免本地时区和夏令时改变日期。
const first = computed(() => new Date(month.value + '-01T00:00:00Z'))
const offset = computed(() => (first.value.getUTCDay() + 6) % 7)
const days = computed(() => {
  const last = new Date(first.value)
  last.setUTCMonth(last.getUTCMonth() + 1, 0)
  return Array.from({ length: last.getUTCDate() }, (_, i) => month.value + '-' + String(i + 1).padStart(2, '0'))
})

function shift(delta: number) {
  const next = new Date(first.value)
  next.setUTCMonth(next.getUTCMonth() + delta)
  if (next.getUTCFullYear() >= 1 && next.getUTCFullYear() <= 9999) month.value = next.toISOString().slice(0, 7)
}

function pick(day: string) {
  if (!start.value || end.value) {
    start.value = day
    end.value = ''
  } else if (day < start.value) {
    end.value = start.value
    start.value = day
  } else {
    end.value = day
  }
}

function apply(from: string, to: string) {
  dialog.value?.close()
  emit('change', from, to)
}
</script>

<template>
  <button id="transaction-date" class="date-trigger" type="button" aria-haspopup="dialog" @click="open">
    <span>{{ label(from, to) }}</span>
    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">
      <rect x="3" y="5" width="18" height="16" rx="3" /><path d="M7 3v4m10-4v4M3 10h18" />
    </svg>
  </button>
  <dialog ref="dialog" aria-label="选择交易日期" @click.self="dialog?.close()">
    <div class="calendar">
      <header>
        <strong>交易日期</strong>
        <button type="button" aria-label="关闭" @click="dialog?.close()">×</button>
      </header>
      <p>选一天查当天，再选一天查区间（含首尾）。</p>
      <div class="months">
        <button type="button" aria-label="上一年" @click="shift(-12)">«</button>
        <button type="button" aria-label="上个月" @click="shift(-1)">‹</button>
        <strong aria-live="polite">{{ first.getUTCFullYear() }}年{{ first.getUTCMonth() + 1 }}月</strong>
        <button type="button" aria-label="下个月" @click="shift(1)">›</button>
        <button type="button" aria-label="下一年" @click="shift(12)">»</button>
      </div>
      <div class="days">
        <span v-for="weekday in '一二三四五六日'" :key="weekday">{{ weekday }}</span>
        <button v-for="(day, i) in days" :key="day" type="button" :aria-label="day"
                :style="i === 0 ? { gridColumnStart: offset + 1 } : undefined"
                :aria-current="day === today ? 'date' : undefined"
                :aria-pressed="!!rangeStart && !!rangeEnd && day >= rangeStart && day <= rangeEnd"
                :class="{ edge: day === rangeStart || day === rangeEnd }" @click="pick(day)">
          {{ i + 1 }}
        </button>
      </div>
      <p aria-live="polite">{{ start ? label(start, end || start) : label(from, to) }}</p>
      <footer>
        <button type="button" @click="apply('', '')">清除日期</button>
        <button type="button" @click="dialog?.close()">取消</button>
        <button type="button" class="apply" :disabled="!start" @click="apply(start, end || start)">应用</button>
      </footer>
    </div>
  </dialog>
</template>

<style scoped>
button {
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--text-strong);
  cursor: pointer;
  font-size: 14px;
}
.date-trigger {
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 38px;
  padding: 0 12px;
  border: 1px solid var(--border);
  background: var(--surface);
}
.date-trigger:hover { border-color: var(--accent); }
svg { color: var(--text-muted); flex-shrink: 0; }
dialog {
  width: min(370px, 100% - 24px);
  max-height: calc(100dvh - 32px);
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 16px;
  background: var(--surface);
  color: var(--text-strong);
  box-shadow: var(--shadow);
}
dialog::backdrop { background: #101c364d; }
.calendar { padding: 16px; }
header, .months, footer { display: flex; align-items: center; justify-content: space-between; }
header button, .months button { width: 34px; height: 34px; font-size: 21px; }
p { color: var(--text-muted); margin: 4px 0 12px; font-size: 13px; }
.months { font-size: 15px; }
.days {
  display: grid;
  grid-template-columns: repeat(7, 1fr);
  text-align: center;
  margin-block: 8px 14px;
  row-gap: 3px;
  grid-template-rows: 30px repeat(6, 38px);
}
.days span { color: var(--text-muted); font-size: 13px; }
.days button[aria-current] { text-decoration: underline; text-underline-offset: 4px; }
.days button[aria-pressed=true] { background: var(--accent-soft); color: var(--accent); border-radius: 0; }
.calendar button:hover:enabled { background: var(--surface-muted); }
.days button.edge, footer .apply, .calendar button.edge:hover, .calendar .apply:hover:enabled {
  background: var(--accent);
  color: var(--surface);
  border-radius: 8px;
}
footer { gap: 6px; border-top: 1px solid var(--border); padding-top: 12px; }
footer button { padding: 8px 12px; }
footer button:first-child { margin-right: auto; color: var(--accent); padding-inline: 4px; }
button:disabled { opacity: .45; cursor: not-allowed; }
</style>
