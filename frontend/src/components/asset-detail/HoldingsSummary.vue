<script setup lang="ts">
import { computed } from 'vue'
import EmptyState from '@/components/shared/EmptyState.vue'
import { annualizedPercent, missingValue, money, shareCount, unitPrice } from '@/components/shared/numberDisplay'
import { gainClass, gainText, missingReason } from '@/components/overview/positionDisplay'
import type { AssetDetailHolding, Currency } from '@/types/portfolio'
import { holdingsTotals } from './holdingsSummary'

const props = defineProps<{
  holdings: AssetDetailHolding[] | null
  annualizedReturn: string | null
  currency: Currency
}>()

const rows = computed(() => props.holdings ?? [])
const totals = computed(() => holdingsTotals(rows.value))
const missingPriceCount = computed(() => rows.value.filter(row =>
  row.market_value_unrounded === null && row.latest_price === null,
).length)
const missingFxCount = computed(() => rows.value.filter(row =>
  row.market_value_unrounded === null && row.valuation_fx_rate === null,
).length)

const holdingRateReason = computed(() => {
  if (totals.value.missingValuationCount) return '存在缺价或缺汇率持仓，无法汇总持仓收益率'
  if (totals.value.holdingGainPct === null) return '持仓成本为零，无法计算持仓收益率'
  return undefined
})
const cumulativeRateReason = computed(() => {
  if (totals.value.missingValuationCount) return '存在缺价或缺汇率持仓，无法汇总自建账起累计收益率'
  if (totals.value.cumulativeGainPct === null) return '累计投入成本为零，无法计算自建账起累计收益率'
  return undefined
})
const valuationReason = computed(() => {
  if (!totals.value.missingValuationCount) return undefined
  const reasons = [
    missingPriceCount.value && `${missingPriceCount.value} 组缺价`,
    missingFxCount.value && `${missingFxCount.value} 组缺汇率`,
  ].filter(Boolean)
  return `估值不完整${reasons.length ? `（${reasons.join('、')}）` : ''}，合计不完整`
})
const annualizedReason = computed(() => props.annualizedReturn !== null
  ? undefined
  : valuationReason.value
    ? `${valuationReason.value}，无法计算年化收益率`
    : '现金流样本不足')

function annualizedText(value: string | null): string {
  const formatted = annualizedPercent(value)
  if (value === null) return formatted
  const [whole = '0', fraction = ''] = value.replace(/^[+-]/, '').split('.')
  const magnitude = BigInt(`${whole}${fraction}` || '0')
  if (magnitude === 0n) return formatted
  return value.startsWith('-') ? `${formatted} ↓` : `+${formatted} ↑`
}

function venueLabel(venue: AssetDetailHolding['venue']): string {
  return venue === 'exchange' ? '场内' : '场外'
}

function sharesTotal(): string {
  return shareCount(totals.value.shares)
}
</script>

<template>
  <div v-if="!holdings?.length" class="holdings-summary__empty">
    <EmptyState title="暂无该资产的持仓记录" />
  </div>

  <div v-else class="holdings-summary">
    <dl class="holdings-summary__rates" aria-label="资产收益率汇总">
      <div class="holdings-summary__rate">
        <dt>持仓收益率</dt>
        <dd :class="gainClass(totals.holdingGainPct)" :title="holdingRateReason">
          {{ gainText(totals.holdingGainPct, 'pct') }}
        </dd>
        <small>持仓收益 ÷ 当前持仓成本</small>
      </div>
      <div class="holdings-summary__rate">
        <dt>自建账起累计收益率</dt>
        <dd :class="gainClass(totals.cumulativeGainPct)" :title="cumulativeRateReason">
          {{ gainText(totals.cumulativeGainPct, 'pct') }}
        </dd>
        <small>累计收益（不含建账前收益）÷ 累计投入成本</small>
      </div>
      <div class="holdings-summary__rate">
        <dt>年化收益率</dt>
        <dd
          :class="gainClass(annualizedReturn)"
          :title="annualizedReason"
        >
          {{ annualizedText(annualizedReturn) }}
        </dd>
        <small>该资产跨渠道、场所合并 IRR</small>
      </div>
    </dl>

    <div class="holdings-summary__table-wrap" tabindex="0" aria-label="持仓明细，可横向滚动">
      <table class="holdings-summary__table">
        <thead>
          <tr>
            <th scope="col">渠道 / 场所</th>
            <th scope="col" class="numeric">持有份额</th>
            <th scope="col" class="numeric">成本价</th>
            <th scope="col" class="numeric">市值</th>
            <th scope="col" class="numeric">收益</th>
            <th scope="col" class="numeric">持仓收益率</th>
            <th scope="col" class="numeric">累计收益率</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rows" :key="`${row.channel_id ?? 'none'}-${row.venue}`">
            <th scope="row">
              <span class="holdings-summary__channel">{{ row.channel_name || '未知渠道' }}</span>
              <span class="holdings-summary__venue" :class="`holdings-summary__venue--${row.venue}`">
                {{ venueLabel(row.venue) }}
              </span>
            </th>
            <td class="numeric">{{ shareCount(row.shares) }}</td>
            <td class="numeric" :title="`原币摊薄单价（${currency}）`">
              {{ row.cost_per_share === null ? missingValue : unitPrice(row.cost_per_share, currency) }}
            </td>
            <td class="numeric" :title="row.market_value === null ? valuationReason : undefined">
              {{ row.market_value === null ? missingValue : money(row.market_value) }}
            </td>
            <td
              class="numeric"
              :class="gainClass(row.holding_gain)"
              :title="row.holding_gain === null ? valuationReason : undefined"
            >
              {{ gainText(row.holding_gain, 'signedMoney') }}
            </td>
            <td
              class="numeric"
              :class="gainClass(row.holding_gain_pct)"
              :title="missingReason(row, 'holding_gain_pct')"
            >
              {{ gainText(row.holding_gain_pct, 'pct') }}
            </td>
            <td
              class="numeric"
              :class="gainClass(row.cumulative_gain_pct)"
              :title="missingReason(row, 'cumulative_gain_pct')"
            >
              {{ gainText(row.cumulative_gain_pct, 'pct') }}
            </td>
          </tr>
        </tbody>
        <tfoot>
          <tr>
            <th scope="row">合计</th>
            <td class="numeric">{{ sharesTotal() }}</td>
            <td class="numeric holdings-summary__cost-total">
              <span>持仓成本</span>
              <strong>{{ money(totals.remainingCost) }}</strong>
            </td>
            <td class="numeric" :title="totals.marketValue === null ? valuationReason : undefined">
              {{ totals.marketValue === null ? missingValue : money(totals.marketValue) }}
            </td>
            <td class="numeric" :class="gainClass(totals.holdingGain)" :title="valuationReason">
              {{ gainText(totals.holdingGain, 'signedMoney') }}
            </td>
            <td class="numeric" :class="gainClass(totals.holdingGainPct)" :title="holdingRateReason">
              {{ gainText(totals.holdingGainPct, 'pct') }}
            </td>
            <td class="numeric" :class="gainClass(totals.cumulativeGainPct)" :title="cumulativeRateReason">
              {{ gainText(totals.cumulativeGainPct, 'pct') }}
            </td>
          </tr>
        </tfoot>
      </table>
    </div>
  </div>
</template>

<style scoped>
.holdings-summary { display: grid; gap: 16px; }
.holdings-summary__empty :deep(.empty) { padding: 36px 20px; }
.holdings-summary__rates { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin: 0; }
.holdings-summary__rate { min-width: 0; padding: 12px 14px; background: var(--surface-muted); border-radius: 8px; }
.holdings-summary__rate dt, .holdings-summary__rate small { color: var(--text-muted); font-size: 12px; }
.holdings-summary__rate dd { margin: 4px 0; color: var(--text-strong); font-size: 19px; font-weight: 650; overflow-wrap: anywhere; }
.holdings-summary__rate small { display: block; line-height: 1.45; }
.holdings-summary__table-wrap { max-height: min(440px, 60vh); overflow: auto; border: 1px solid var(--border); border-radius: 8px; background: var(--surface); }
.holdings-summary__table { width: 100%; min-width: 790px; border-collapse: separate; border-spacing: 0; font-size: 13px; }
th, td { padding: 10px 12px; border-bottom: 1px solid var(--border); white-space: nowrap; }
thead th { position: sticky; top: 0; z-index: 1; background: var(--surface); color: var(--text-muted); font-size: 11.5px; font-weight: 550; text-align: left; }
tbody th { text-align: left; font-weight: 550; }
.numeric { text-align: right; font-variant-numeric: tabular-nums; }
.holdings-summary__channel { margin-right: 8px; color: var(--text-strong); }
.holdings-summary__venue { display: inline-flex; align-items: center; padding: 2px 7px; border-radius: 999px; font-size: 11px; font-weight: 550; }
.holdings-summary__venue--otc { color: #1d4ed8; background: rgba(59, 130, 246, .11); }
.holdings-summary__venue--exchange { color: #7c3aed; background: rgba(139, 92, 246, .12); }
tfoot th, tfoot td { position: sticky; bottom: 0; z-index: 1; background: var(--surface-muted); color: var(--text-strong); font-weight: 650; border-bottom: 0; box-shadow: 0 -1px var(--border); }
.holdings-summary__cost-total span, .holdings-summary__cost-total strong { display: block; }
.holdings-summary__cost-total span { color: var(--text-muted); font-size: 11px; font-weight: 500; }
.holdings-summary__cost-total strong { margin-top: 2px; }
.pt__gain--up { color: var(--up) !important; }
.pt__gain--down { color: var(--down) !important; }

@media (max-width: 720px) {
  .holdings-summary__rates { grid-template-columns: 1fr; }
  .holdings-summary__rate { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: baseline; column-gap: 12px; }
  .holdings-summary__rate dd { text-align: right; }
  .holdings-summary__rate small { grid-column: 1 / -1; }
}
</style>
