<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { GainPoint } from '@/types/analytics'
import { gainClass, gainText } from '@/utils/numberDisplay'
import { gainSeries } from './gainSeries'

const props = defineProps<{ points: GainPoint[] }>()
const chart = computed(() => gainSeries(props.points))
const index = ref(props.points.length - 1)
watch(() => props.points, rows => { index.value = rows.length - 1 })
const selected = computed(() => props.points[index.value])
const marker = computed(() => chart.value?.markers[index.value])
const gaps = computed(() => props.points.filter(p => p.total_gain === null).length)
const hasEstimates = computed(() => props.points.some(p => p.estimated))

function inspect(event: PointerEvent) {
  if (!chart.value) return
  const { left, width } = (event.currentTarget as HTMLElement).getBoundingClientRect()
  const x = (event.clientX - left) / width * 100
  const positions = chart.value.markers
  let lo = 0, hi = positions.length - 1
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2)
    if (x <= (positions[mid]!.x + positions[mid + 1]!.x) / 2) hi = mid
    else lo = mid + 1
  }
  index.value = lo
}

function step(by: number) {
  index.value = Math.max(0, Math.min(index.value + by, props.points.length - 1))
}
</script>

<template>
  <section v-if="selected" id="chart" class="panel history" aria-labelledby="gain-title">
    <header>
      <h3 id="gain-title">累计收益走势</h3>
      <div class="date">
        <button type="button" aria-label="上一个结算日" :disabled="index === 0" @click="step(-1)">‹</button>
        <time :datetime="selected.date">{{ selected.date }}</time>
        <button type="button" aria-label="下一个结算日" :disabled="index === points.length - 1" @click="step(1)">›</button>
      </div>
    </header>
    <dl>
      <div>
        <dt>累计收益 <span v-if="selected.estimated" class="badge">暂估</span></dt>
        <dd :class="gainClass(selected.total_gain)">{{ gainText(selected.total_gain, 'signedMoney') }}</dd>
      </div>
      <div>
        <dt>持仓收益</dt>
        <dd :class="gainClass(selected.holding_gain)">{{ gainText(selected.holding_gain, 'signedMoney') }}</dd>
      </div>
      <div>
        <dt>已实现收益</dt>
        <dd :class="gainClass(selected.realized_gain)">{{ gainText(selected.realized_gain, 'signedMoney') }}</dd>
      </div>
    </dl>

    <div v-if="chart && marker" class="graph">
      <div class="axis" aria-hidden="true">
        <span v-for="tick in chart.ticks" :key="tick.label" :style="{ top: tick.y + '%' }">{{ tick.label }}</span>
      </div>
      <div class="plot" role="slider" tabindex="0" aria-label="查看结算日收益"
           :aria-valuemin="1" :aria-valuemax="points.length" :aria-valuenow="index + 1"
           :aria-valuetext="selected.date + ' 累计收益 ' + (selected.total_gain === null ? '缺少行情' : gainText(selected.total_gain, 'signedMoney'))"
           @keydown.left.prevent="step(-1)" @keydown.right.prevent="step(1)"
           @keydown.down.prevent="step(-1)" @keydown.up.prevent="step(1)"
           @keydown.home.prevent="index = 0" @keydown.end.prevent="index = points.length - 1"
           @pointerdown="inspect" @pointermove="inspect">
        <svg aria-hidden="true">
          <line v-for="tick in chart.ticks" :key="tick.label" :y1="tick.y + '%'" :y2="tick.y + '%'" x2="100%" stroke="var(--border)" />
          <line v-if="chart.zero !== null" :y1="chart.zero + '%'" :y2="chart.zero + '%'" x2="100%" stroke="var(--text-muted)" stroke-dasharray="4 5" />
          <svg viewBox="0 0 100 100" preserveAspectRatio="none">
            <polyline v-for="(line, i) in chart.lines" :key="i" :points="line" fill="none" stroke="var(--accent)"
                      stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke" />
          </svg>
          <circle v-for="i in chart.singles" :key="i" :cx="chart.markers[i]!.x + '%'" :cy="chart.markers[i]!.y + '%'" r="3" fill="var(--accent)" />
          <line :x1="marker.x + '%'" :x2="marker.x + '%'" y2="100%" stroke="var(--accent)" stroke-dasharray="3 3" opacity=".5" />
          <circle v-if="marker.y !== null" :cx="marker.x + '%'" :cy="marker.y + '%'" r="5" fill="var(--accent)" stroke="var(--surface)" stroke-width="2" />
        </svg>
      </div>
      <div class="ends" :class="{ single: points.length === 1 }">
        <time>{{ chart.first.date }}</time>
        <time v-if="points.length > 1">{{ chart.last.date }}</time>
      </div>
    </div>
    <p v-if="selected.total_gain === null" class="warning" role="status">
      当日缺少{{ selected.missing_price && selected.missing_fx ? '价格和汇率' : selected.missing_fx ? '汇率' : '价格' }}，无法合计收益。
    </p>
    <p v-if="!chart" class="note">当前区间没有可估值的快照。</p>
    <p v-else class="note">累计收益包含持仓收益和已实现收益。{{ gaps ? `有 ${gaps} 天缺少行情。` : '' }}{{ hasEstimates ? '暂估值会随补价更新。' : '' }}</p>
  </section>
</template>

<style scoped>
.history { min-width: 0; font-variant-numeric: tabular-nums; }
header, .date, .ends { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
header { flex-wrap: wrap; }
h3 { margin: 0; }
.date { font-size: 13px; color: var(--text-strong); }
.date button { width: 36px; height: 36px; border: 1px solid var(--border); background: var(--surface); border-radius: 10px; font-size: 22px; color: var(--text); cursor: pointer; }
.date button:disabled { color: var(--border-strong); cursor: default; }
.date button:hover:not(:disabled) { background: var(--accent-soft); color: var(--accent); }
dl { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); margin: 24px 0 0; gap: 12px; }
dt, .note, .warning { font-size: 13px; color: var(--text-muted); }
dd { margin: 4px 0 0; font-size: clamp(16px, 2vw, 23px); font-weight: 650; color: var(--text-strong); overflow-wrap: anywhere; }
.note, .warning { margin: 16px 0 0; }
.warning + .note { margin-top: 4px; }
.warning, .badge { color: var(--warning); }
.badge { margin-left: 6px; background: var(--warning-soft); padding: 2px 6px; font-size: 12px; border-radius: 6px; }
.graph { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 16px; margin: 36px 4px 0 0; font-size: 12px; color: var(--text-muted); }
.axis { position: relative; }
.axis span { position: relative; display: block; text-align: right; height: 0; line-height: 0; }
.plot { position: relative; height: clamp(180px, 26vh, 268px); cursor: crosshair; touch-action: pan-y; }
svg { display: block; width: 100%; height: 100%; overflow: visible; }
.ends { grid-column: 2; }
.ends.single { justify-content: center; }
@media (max-width: 768px) {
  .history { padding: 16px; }
  dl { grid-template-columns: repeat(2, minmax(0, 1fr)); margin-top: 16px; }
  dl > div:first-child { grid-column: 1 / -1; }
  dl > div:first-child dd { font-size: 24px; }
  .graph { gap: 12px 8px; margin-top: 26px; font-size: 11px; }
  .axis { max-width: 27vw; }
  .axis span { white-space: nowrap; overflow: hidden; line-height: 20px; height: 20px; margin-bottom: -20px; transform: translateY(-50%); text-overflow: ellipsis; }
  .ends { grid-column: 1 / -1; }
}
</style>
