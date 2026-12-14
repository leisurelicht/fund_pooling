<script setup lang="ts">
import { computed } from 'vue'
import {
  money,
  originalMoney,
  shareCount,
  annualizedPercent,
  missingValue,
} from '@/components/shared/numberDisplay'
import type { Position } from '@/types/portfolio'

const props = defineProps<{
  holdings: (Position & { channel_id: number; channel_name: string })[] | null
  annualizedReturn: string | null
}>()

// ---------------------------------------------------------------------------
// 涨跌格式化：颜色 + 正负号 + 箭头三重编码
// ---------------------------------------------------------------------------

interface GainPart {
  text: string
  cls: 'gain-up' | 'gain-down' | ''
  arrow: string
}

function gainParts(val: string | null | undefined): GainPart {
  if (val == null || val === '') return { text: missingValue, cls: '', arrow: '' }
  const n = Number(val)
  if (Number.isNaN(n)) return { text: missingValue, cls: '', arrow: '' }
  if (n > 0) return { text: `+${val}`, cls: 'gain-up', arrow: ' ↑' }
  if (n < 0) return { text: val, cls: 'gain-down', arrow: ' ↓' }
  return { text: val, cls: '', arrow: '' }
}

function gainMoney(val: string | null | undefined): string {
  if (val == null || val === '') return missingValue
  const n = Number(val)
  if (Number.isNaN(n)) return missingValue
  return n > 0 ? `+${money(val)}` : money(val)
}

/** 同 gainParts，但 text 追加 % 后缀（用于百分比列）。 */
function gainPctParts(val: string | null | undefined): GainPart {
  const base = gainParts(val)
  if (base.text !== missingValue && base.text !== '') {
    return { ...base, text: `${base.text}%` }
  }
  return base
}

// ---------------------------------------------------------------------------
// 场所胶囊
// ---------------------------------------------------------------------------

function venueLabel(v: string): string {
  return v === 'exchange' ? '场内' : '场外'
}

// ---------------------------------------------------------------------------
// 合计行
// ---------------------------------------------------------------------------

const totals = computed(() => {
  if (!props.holdings || props.holdings.length === 0) return null
  let shares = 0
  let cost = 0
  let mv = 0
  let gain = 0
  for (const h of props.holdings) {
    shares += Number(h.shares)
    cost += Number(h.remaining_cost)
    mv += Number(h.market_value ?? 0)
    gain += Number(h.holding_gain ?? 0)
  }
  return { shares, cost, mv, gain }
})
</script>

<template>
  <section aria-labelledby="hs-title" class="hs">
    <h2 id="hs-title" class="hs__title">我的持仓</h2>

    <!-- 无持仓 -->
    <p v-if="!holdings || holdings.length === 0" class="hs__empty">
      暂无该资产的持仓记录
    </p>

    <template v-else>
      <!-- 三种收益率 -->
      <dl class="hs__rates">
        <div>
          <dt>年化收益率（XIRR）</dt>
          <dd>
            <span v-if="annualizedReturn !== null" class="hs__rate-value">{{
              annualizedPercent(annualizedReturn)
            }}</span>
            <span v-else class="hs__rate-missing" title="现金流样本不足">{{
              missingValue
            }}</span>
          </dd>
        </div>
      </dl>

      <!-- 持仓表格 -->
      <div class="hs__table-wrap">
        <table class="hs__table">
          <thead class="hs__thead">
            <tr>
              <th>渠道 / 场所</th>
              <th class="hs__num">持有份额</th>
              <th class="hs__num">成本价</th>
              <th class="hs__num">市值</th>
              <th class="hs__num">收益</th>
              <th class="hs__num">持仓收益率</th>
              <th class="hs__num">累计收益率</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="h in holdings"
              :key="`${h.channel_id ?? 'x'}-${h.venue}`"
            >
              <!-- 渠道 / 场所 -->
              <td>
                <span>{{ h.channel_name ?? '—' }}</span>
                <span class="hs__capsule" :class="`hs__capsule--${h.venue}`">
                  {{ venueLabel(h.venue) }}
                </span>
              </td>
              <!-- 份额 -->
              <td class="hs__num">{{ shareCount(h.shares) }}</td>
              <!-- 成本价（原币） -->
              <td class="hs__num">
                {{
                  h.cost_per_share != null
                    ? originalMoney(h.cost_per_share, h.currency)
                    : missingValue
                }}
              </td>
              <!-- 市值 -->
              <td class="hs__num">
                {{ h.market_value != null ? money(h.market_value) : missingValue }}
              </td>
              <!-- 收益 -->
              <td class="hs__num" :class="gainParts(h.holding_gain).cls">
                {{ gainMoney(h.holding_gain)
                }}{{ gainParts(h.holding_gain).arrow }}
              </td>
              <!-- 持仓收益率 -->
              <td class="hs__num" :class="gainPctParts(h.holding_gain_pct).cls">
                {{ gainPctParts(h.holding_gain_pct).text
                }}{{ gainPctParts(h.holding_gain_pct).arrow }}
              </td>
              <!-- 累计收益率 -->
              <td class="hs__num" :class="gainPctParts(h.cumulative_gain_pct).cls">
                {{ gainPctParts(h.cumulative_gain_pct).text
                }}{{ gainPctParts(h.cumulative_gain_pct).arrow }}
              </td>
            </tr>
          </tbody>
          <tfoot v-if="totals" class="hs__tfoot">
            <tr>
              <td class="hs__totals-label">合计</td>
              <td class="hs__num hs__totals-val">
                {{ shareCount(String(totals.shares)) }}
              </td>
              <td class="hs__num hs__totals-val">
                <span class="hs__totals-hint">持仓成本</span>{{ money(String(totals.cost)) }}
              </td>
              <td class="hs__num hs__totals-val">
                {{ money(String(totals.mv)) }}
              </td>
              <td
                class="hs__num hs__totals-val"
                :class="gainParts(String(totals.gain)).cls"
              >
                {{ gainMoney(String(totals.gain))
                }}{{ gainParts(String(totals.gain)).arrow }}
              </td>
              <td class="hs__num hs__totals-val" />
              <td class="hs__num hs__totals-val" />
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
  gap: 24px;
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
  color: var(--text-strong);
}

.hs__rate-missing {
  color: var(--text-muted);
  font-weight: 400;
  cursor: help;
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
  color: var(--text);
  white-space: nowrap;
  border-bottom: 1px solid var(--border);
}

.hs__num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

/* 涨跌色 */
.gain-up { color: var(--up); }
.gain-down { color: var(--down); }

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

/* 合计行涨跌色保留 */
.hs__totals-val.gain-up { color: var(--up); }
.hs__totals-val.gain-down { color: var(--down); }
</style>