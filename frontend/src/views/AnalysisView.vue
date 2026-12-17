<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import GainChart from '@/components/analytics/GainChart.vue'
import { usePageScroll } from '@/composables/usePageScroll'
import { usePerformance } from '@/composables/usePerformance'
import { ranges, type PerformanceRange } from '@/types/analytics'
import { gainClass, gainText } from '@/utils/numberDisplay'

const route = useRoute()
const router = useRouter()
const range = computed<PerformanceRange>(() => {
  const selected = route.query.range
  return typeof selected === 'string' && Object.hasOwn(ranges, selected) ? selected as PerformanceRange : 'all'
})
const { report, loading, error, retry } = usePerformance(range)
usePageScroll(() => loading.value)

function choose(value: PerformanceRange) {
  if (value !== range.value) {
    void router.replace({ query: { ...route.query, range: value === 'all' ? undefined : value } })
  }
}
</script>

<template>
  <div class="analysis page">
    <header>
      <h2>收益分析</h2>
      <div class="ranges" role="group" aria-label="分析时间范围">
        <button v-for="(label, key) in ranges" :key="key" type="button"
                :aria-pressed="range === key" @click="choose(key)">{{ label }}</button>
      </div>
    </header>

    <div v-if="loading" class="panel state" role="status">正在读取收益记录…</div>
    <div v-else-if="error" class="panel state" role="alert">
      <p>{{ error }}</p>
      <button class="ghost-button" type="button" @click="retry">重试</button>
    </div>
    <div v-else-if="!report?.points.length" class="panel state">
      <svg viewBox="0 0 32 32" width="36" height="36" role="presentation" fill="none"
           stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
        <path d="M4 4v24h24M9 21l6-8 5 3 7-10" />
      </svg>
      <h3>{{ range === 'all' ? '暂无已结算快照' : '所选时段没有已结算快照' }}</h3>
      <template v-if="range === 'all'">
        <p>首次日结后，这里会显示累计收益走势和月度收益。已有历史交易时，可以在设置中重算快照。</p>
        <RouterLink :to="{ name: 'settings' }">前往设置</RouterLink>
      </template>
      <button v-else type="button" class="ghost-button" @click="choose('all')">查看全部</button>
    </div>
    <template v-else>
      <GainChart :points="report.points" />
      <section class="panel monthly" aria-labelledby="monthly-title">
        <h3 id="monthly-title">月度收益</h3>
        <p>仅汇总所选时段内的已结算日收益。缺少快照、前日基准或有无法计算的日期时，合计显示为「—」。</p>
        <table>
          <thead><tr><th>月份</th><th>统计日期</th><th>收益（元）</th></tr></thead>
          <tbody>
            <tr v-for="row in report.months" :key="row.start">
              <th scope="row">{{ row.start.slice(0, 7) }}</th>
              <td>
                {{ row.start.slice(5) }}<template v-if="row.start !== row.end"> 至 {{ row.end.slice(5) }}</template>
                <small v-if="row.unavailable_days">{{ row.unavailable_days }} 天无法计算</small>
                <small v-else-if="row.estimated">暂估</small>
              </td>
              <td :class="gainClass(row.gain)">{{ gainText(row.gain, 'signedMoney') }}</td>
            </tr>
          </tbody>
        </table>
      </section>
      <p class="footnote">按上海时间日结。补录或更正历史交易后，可前往<RouterLink :to="{ name: 'settings' }">设置</RouterLink>重算快照。</p>
    </template>
  </div>
</template>

<style scoped>
.analysis { display: grid; gap: 16px; min-width: 0; grid-template-columns: minmax(0, 1fr); }
header { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
h2 { margin: 0; font-size: 24px; color: var(--text-strong); }
.ranges { display: flex; padding: 3px; gap: 2px; background: var(--surface); border-radius: 12px; border: 1px solid var(--border); }
.ranges button { flex: 1 0 auto; font-size: 13px; padding: 0 14px; min-height: 36px; color: var(--text); border: none; border-radius: 9px; background: transparent; cursor: pointer; }
.ranges button:hover:not([aria-pressed="true"]) { background: var(--surface-muted); }
.ranges [aria-pressed="true"] { background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.state { padding: 60px 20px; text-align: center; font-size: 14px; color: var(--text-muted); }
.state svg { color: var(--accent); margin-bottom: 12px; }
.state p { max-width: 32em; margin: 0 auto 16px; }
.footnote a { white-space: nowrap; }
.monthly p, .footnote { margin: 0; font-size: 13px; color: var(--text-muted); }
table { width: 100%; border-collapse: collapse; font-size: 14px; font-variant-numeric: tabular-nums; margin-top: 12px; }
th, td { text-align: left; font-weight: 400; padding: 12px 8px; border-bottom: 1px solid var(--border); }
thead th { font-size: 13px; color: var(--text-muted); }
tbody th { font-weight: 500; color: var(--text-strong); }
tr > :last-child { text-align: right; overflow-wrap: anywhere; }
tbody tr:last-child > * { border-bottom: 0; }
small { margin-left: 8px; color: var(--warning); font-size: 12px; }
.analysis :deep(.pt__gain--up) { color: var(--up); }
.analysis :deep(.pt__gain--down) { color: var(--down); }
@media (max-width: 768px) {
  :global(.app-main:has(> .analysis)) { padding-inline: var(--layout-inset); }
  .ranges { width: 100%; }
  .ranges button { padding: 0 4px; min-height: 40px; }
  .monthly { padding: 16px; }
  table { font-size: 13px; }
  th, td { padding: 10px 2px; }
  tbody th { white-space: nowrap; }
  small { display: block; margin-left: 0; }
  .footnote { padding-right: 64px; }
}
</style>
