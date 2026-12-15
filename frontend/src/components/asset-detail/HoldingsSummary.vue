<script setup lang="ts">
import { computed } from 'vue'
import { gainClass, gainText } from '@/components/overview/positionDisplay'
import { annualizedPercent, missingValue, money, shareCount, unitPrice } from '@/components/shared/numberDisplay'
import type { AssetDetail } from '@/types/portfolio'

const props = defineProps<{
  holdings: AssetDetail['holdings']
  totals: AssetDetail['totals']
  annualizedReturn: string | null
}>()

const gaps = computed(() => {
  const totals = props.totals
  if (!totals) return ''
  return [
    totals.missing_price && `${totals.missing_price} 行缺价`,
    totals.missing_fx && `${totals.missing_fx} 行缺汇率`,
  ].filter(Boolean).join('、')
})
</script>

<template>
  <section aria-labelledby="hs-title" class="hs">
    <h2 id="hs-title" class="hs__title">我的持仓</h2>
    <p v-if="!holdings?.length || !totals" class="hs__empty">暂无该资产的持仓记录</p>
    <template v-else>
      <dl class="hs__rates">
        <div>
          <dt>累计收益</dt>
          <dd :class="gainClass(totals.total_gain)">{{ gainText(totals.total_gain, 'signedMoney') }}</dd>
        </div>
        <div>
          <dt>自建账起累计收益率</dt>
          <dd :class="gainClass(totals.cumulative_gain_pct)"
            :title="totals.cumulative_gain_pct === null ? gaps || '累计投入为零' : undefined">
            {{ gainText(totals.cumulative_gain_pct, 'pct') }}
          </dd>
        </div>
        <div>
          <dt>年化收益率（XIRR）</dt>
          <dd :class="gainClass(annualizedReturn)">
            <span v-if="annualizedReturn === null" class="hs__rate-missing"
              :title="gaps || '现金流样本不足'">{{ missingValue }}</span>
            <template v-else>{{ annualizedPercent(annualizedReturn) }}</template>
          </dd>
        </div>
      </dl>
      <p v-if="gaps" class="hs__gaps">
        {{ gaps }}。持仓成本、市值和持仓收益只合计可估值的行，累计收益和年化收益率暂不可用。
      </p>

      <div class="hs__table-wrap">
        <table class="hs__table">
          <thead class="hs__thead">
            <tr>
              <th>渠道 / 场所</th>
              <th class="hs__num">持有份额</th>
              <th class="hs__num">成本价</th>
              <th class="hs__num">市值</th>
              <th class="hs__num">持仓收益</th>
              <th class="hs__num">持仓收益率</th>
              <th class="hs__num">累计收益率</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="h in holdings" :key="`${h.channel_id}-${h.venue}`">
              <td>
                <span>{{ h.channel_name }}</span>
                <span class="hs__capsule" :class="`hs__capsule--${h.venue}`">
                  {{ h.venue === 'exchange' ? '场内' : '场外' }}
                </span>
              </td>
              <td class="hs__num">{{ shareCount(h.shares) }}</td>
              <td class="hs__num">
                {{ h.cost_per_share !== null ? unitPrice(h.cost_per_share, h.currency) : missingValue }}
              </td>
              <td class="hs__num">{{ h.market_value !== null ? money(h.market_value) : missingValue }}</td>
              <td class="hs__num" :class="gainClass(h.holding_gain)">
                {{ gainText(h.holding_gain, 'signedMoney') }}
              </td>
              <td class="hs__num" :class="gainClass(h.holding_gain_pct)">
                {{ gainText(h.holding_gain_pct, 'pct') }}
              </td>
              <td class="hs__num" :class="gainClass(h.cumulative_gain_pct)">
                {{ gainText(h.cumulative_gain_pct, 'pct') }}
              </td>
            </tr>
          </tbody>
          <tfoot class="hs__tfoot">
            <tr>
              <td class="hs__totals-label">合计</td>
              <td class="hs__num hs__totals-val">{{ shareCount(totals.shares) }}</td>
              <td class="hs__num hs__totals-val">
                <span class="hs__totals-hint">持仓成本</span>
                {{ totals.remaining_cost !== null ? money(totals.remaining_cost) : missingValue }}
              </td>
              <td class="hs__num hs__totals-val">
                {{ totals.market_value !== null ? money(totals.market_value) : missingValue }}
              </td>
              <td class="hs__num hs__totals-val" :class="gainClass(totals.holding_gain)">
                {{ gainText(totals.holding_gain, 'signedMoney') }}
              </td>
              <td class="hs__num hs__totals-val" :class="gainClass(totals.holding_gain_pct)">
                {{ gainText(totals.holding_gain_pct, 'pct') }}
              </td>
              <td class="hs__num hs__totals-val" :class="gainClass(totals.cumulative_gain_pct)">
                {{ gainText(totals.cumulative_gain_pct, 'pct') }}
              </td>
            </tr>
          </tfoot>
        </table>
      </div>
    </template>
  </section>
</template>

<style scoped>
/* ------------------------------------------------------------------ */
/* 容器 */
/* ------------------------------------------------------------------ */

.hs {
  padding: 20px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
}

.hs__title {
  margin: 0 0 14px;
  font-size: 18px;
  color: var(--text-strong);
}

/* ------------------------------------------------------------------ */
/* 空态 */
/* ------------------------------------------------------------------ */

.hs__empty {
  margin: 0;
  padding: 32px 0;
  text-align: center;
  font-size: 14px;
  color: var(--text-muted);
}

/* ------------------------------------------------------------------ */
/* 三种收益率 */
/* ------------------------------------------------------------------ */

.hs__rates {
  display: flex;
  flex-wrap: wrap;
  gap: 12px 24px;
  overflow-wrap: anywhere;
  color: var(--text-strong);
  margin: 0 0 14px;
  padding: 10px 14px;
  background: var(--surface-muted);
  border-radius: 8px;
}

.hs__rates dt {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-muted);
  margin: 0 0 2px;
}

.hs__rates dd {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  text-align: right;
}

.hs__rate-missing {
  color: var(--text-muted);
  font-weight: 400;
  cursor: help;
}

.hs__gaps {
  margin: 0 0 14px;
  color: var(--warning);
  font-size: 13px;
}

/* ------------------------------------------------------------------ */
/* 表格容器 */
/* ------------------------------------------------------------------ */

.hs__table-wrap {
  overflow-x: auto;
  border: 1px solid var(--border);
  border-radius: 8px;
}

.hs__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 14px;
  color: var(--text);
}

/* ------------------------------------------------------------------ */
/* 表头 */
/* ------------------------------------------------------------------ */

.hs__thead th {
  padding: 9px 12px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-muted);
  text-align: left;
  white-space: nowrap;
  background: var(--surface-muted);
  border-bottom: 1px solid var(--border);
}

/* 表头数字列与数据行同向对齐，避免 .hs__thead th 的 left 覆盖 .hs__num 的 right */
.hs__thead th.hs__num {
  text-align: right;
}

/* ------------------------------------------------------------------ */
/* 行 */
/* ------------------------------------------------------------------ */

.hs__table tbody td {
  padding: 10px 12px;
  white-space: nowrap;
  border-bottom: 1px solid var(--border);
}

.hs__num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

/* ------------------------------------------------------------------ */
/* 场所胶囊 */
/* ------------------------------------------------------------------ */

.hs__capsule {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 12px;
  font-weight: 500;
}

.hs__capsule--exchange {
  background: var(--accent-soft);
  color: var(--accent);
}

.hs__capsule--otc {
  background: var(--ok-soft);
  color: var(--ok);
}

/* ------------------------------------------------------------------ */
/* 合计行（sticky bottom） */
/* ------------------------------------------------------------------ */

.hs__tfoot {
  position: sticky;
  bottom: 0;
}

.hs__tfoot td {
  background: var(--surface-muted);
  border-top: 2px solid var(--border-strong);
}

.hs__totals-label {
  padding: 10px 12px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-strong);
}

.hs__totals-val {
  padding: 10px 12px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-strong);
}

/* 合计行成本列的「持仓成本」标签，与表头的「成本价」（原币单价）区分 */
.hs__totals-hint {
  margin-right: 4px;
  font-size: 11px;
  font-weight: 500;
  color: var(--text-muted);
}

/* 与总览持仓的涨跌格式一致 */
.pt__gain--up { color: var(--up); }
.pt__gain--down { color: var(--down); }
</style>
