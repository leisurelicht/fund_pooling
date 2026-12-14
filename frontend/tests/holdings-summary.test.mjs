import assert from 'node:assert/strict'
import test from 'node:test'
import { holdingsTotals } from '../src/components/asset-detail/holdingsSummary.ts'

function holding(overrides = {}) {
  return {
    asset_code: '000001',
    asset_name: '样例基金',
    asset_type: 'mix',
    channel_id: 1,
    channel_name: '渠道',
    venue: 'otc',
    currency: 'CNY',
    shares: '1.0000',
    available_shares: '1.0000',
    cost_per_share: '100.0000',
    remaining_cost: '100.00',
    remaining_cost_original: '100.00',
    cost_fx_rate: '1.000000',
    latest_price: '120.0000',
    price_date: '2026-12-13',
    valuation_fx_rate: '1.000000',
    valuation_fx_date: '2026-12-13',
    market_value: '120.00',
    market_value_original: '120.00',
    holding_gain: '20.00',
    holding_gain_pct: '20.00',
    cumulative_gain_pct: '10.00',
    realized_gain: '0.00',
    holding_days: 365,
    weight: '100.00',
    fee_total: '0.00',
    missing_fee_count: 0,
    invested_cost: '1000.00000000',
    gain_since_open: '100.00000000',
    remaining_cost_unrounded: '100.00000000',
    market_value_unrounded: '120.00000000000000',
    holding_gain_unrounded: '20.00000000000000',
    ...overrides,
  }
}

test('跨渠道先合并未舍入金额再计算两种收益率', () => {
  const result = holdingsTotals([
    holding(),
    holding({
      channel_id: 2,
      channel_name: '券商',
      venue: 'exchange',
      shares: '2.5000',
      remaining_cost: '300.00',
      market_value: '315.00',
      holding_gain: '15.00',
      holding_gain_pct: '5.00',
      cumulative_gain_pct: '7.50',
      invested_cost: '2000.00000000',
      gain_since_open: '150.00000000',
      remaining_cost_unrounded: '300.00000000',
      market_value_unrounded: '315.00000000000000',
      holding_gain_unrounded: '15.00000000000000',
    }),
  ])

  assert.deepEqual(result, {
    shares: '3.5000',
    remainingCost: '400.00',
    marketValue: '435.00',
    holdingGain: '35.00',
    holdingGainPct: '8.75',
    cumulativeGainPct: '8.33',
    missingValuationCount: 0,
  })
})

test('缺价持仓保留成本和份额，但不伪造部分合计或收益率', () => {
  const result = holdingsTotals([
    holding(),
    holding({
      market_value: null,
      holding_gain: null,
      holding_gain_pct: null,
      cumulative_gain_pct: null,
      market_value_unrounded: null,
      holding_gain_unrounded: null,
    }),
  ])

  assert.equal(result.shares, '2.0000')
  assert.equal(result.remainingCost, '200.00')
  assert.equal(result.marketValue, null)
  assert.equal(result.holdingGain, null)
  assert.equal(result.holdingGainPct, null)
  assert.equal(result.cumulativeGainPct, null)
  assert.equal(result.missingValuationCount, 1)
})

test('零成本不能生成百分比，负收益按百分之一精度四舍五入', () => {
  const zeroCost = holdingsTotals([
    holding({
      remaining_cost: '0.00',
      holding_gain: '1.00',
      remaining_cost_unrounded: '0.00000000',
      holding_gain_unrounded: '1.00000000000000',
      invested_cost: '0.00000000',
      gain_since_open: '1.00000000',
    }),
  ])
  assert.equal(zeroCost.holdingGainPct, null)
  assert.equal(zeroCost.cumulativeGainPct, null)

  const negative = holdingsTotals([
    holding({
      remaining_cost: '8.00',
      holding_gain: '-1.00',
      holding_gain_pct: '-12.50',
      remaining_cost_unrounded: '8.00000000',
      holding_gain_unrounded: '-1.00000000000000',
      gain_since_open: '-1.00000000',
    }),
  ])
  assert.equal(negative.holdingGainPct, '-12.50')
  assert.equal(negative.cumulativeGainPct, '-0.10')
})

test('合计金额与持仓收益率先合并未舍入基础，再按偶数舍入到分', () => {
  const row = holding({
    remaining_cost: '1.00',
    market_value: '1.00',
    holding_gain: '0.00',
    holding_gain_pct: '0.40',
    cumulative_gain_pct: '0.40',
    invested_cost: '1.00000000',
    gain_since_open: '0.00400000000000',
    remaining_cost_unrounded: '1.00000000',
    market_value_unrounded: '1.00400000000000',
    holding_gain_unrounded: '0.00400000000000',
  })
  const result = holdingsTotals([row, { ...row, channel_id: 2 }])

  assert.equal(result.remainingCost, '2.00')
  assert.equal(result.marketValue, '2.01')
  assert.equal(result.holdingGain, '0.01')
  assert.equal(result.holdingGainPct, '0.40')
  assert.equal(result.cumulativeGainPct, '0.40')
})

test('中点百分比遵循后端 Decimal 的 ROUND_HALF_EVEN', () => {
  const result = holdingsTotals([
    holding({
      remaining_cost_unrounded: '20000',
      holding_gain_unrounded: '201',
      market_value_unrounded: '20201',
      invested_cost: '20000',
      gain_since_open: '201',
    }),
  ])
  assert.equal(result.holdingGainPct, '1.00')
  assert.equal(result.cumulativeGainPct, '1.00')
})

test('解析 Decimal 科学计数法，避免极小外币成本让摘要崩溃', () => {
  const result = holdingsTotals([
    holding({
      remaining_cost_unrounded: '1E-8',
      market_value_unrounded: '2E-8',
      holding_gain_unrounded: '1E-8',
      invested_cost: '1e-8',
      gain_since_open: '1E-8',
    }),
  ])
  assert.equal(result.holdingGainPct, '100.00')
  assert.equal(result.cumulativeGainPct, '100.00')
})
