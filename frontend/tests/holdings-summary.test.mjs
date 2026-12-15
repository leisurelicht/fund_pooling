import assert from 'node:assert/strict'
import test from 'node:test'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { default: HoldingsSummary } = await server.ssrLoadModule('/src/components/asset-detail/HoldingsSummary.vue')

const row = {
  channel_id: 1, channel_name: '银行', venue: 'otc', currency: 'CNY', shares: '1.0000',
  cost_per_share: '1.0000', market_value: '1.00', holding_gain: '0.00',
  holding_gain_pct: '0.40', cumulative_gain_pct: '0.40',
}
const totals = {
  shares: '2.0000', remaining_cost: '2.00', market_value: '2.01', holding_gain: '0.01',
  holding_gain_pct: '0.40', total_gain: '0.01', cumulative_gain_pct: '0.40',
  missing_price: 0, missing_fx: 0,
}

test('合计按接口金额显示，保留渠道行舍入前的分位', async () => {
  const html = await renderToString(h(HoldingsSummary, {
    holdings: [row, { ...row, channel_id: 2, channel_name: '直销' }],
    totals, annualizedReturn: null,
  }))
  const footer = html.slice(html.indexOf('<tfoot'))
  assert.match(footer, /¥2\.01/)
  assert.match(footer, /\+¥0\.01 ↑/)
  assert.match(html, /现金流样本不足/)
})

test('资产累计包含历史收益，持仓收益不包含，累计收益率采用跨渠道结果', async () => {
  const html = await renderToString(h(HoldingsSummary, {
    holdings: [{ ...row, shares: '100.0000', market_value: '1000.00', cost_per_share: '10.0000',
      holding_gain_pct: '0.00', cumulative_gain_pct: '5.00' }],
    totals: { ...totals, shares: '100.0000', remaining_cost: '1000.00', market_value: '1000.00',
      holding_gain: '0.00', holding_gain_pct: '0.00', total_gain: '400.00', cumulative_gain_pct: '13.33' },
    annualizedReturn: '10.0000',
  }))
  assert.match(html, /累计收益<.*\+¥400\.00 ↑/)
  assert.match(html, /自建账起累计收益率.*\+13\.33% ↑/)
  assert.match(html, /<tbody.*¥0\.00.*\+5\.00% ↑/)
})

test('缺少行情时合计不显示零，仍保留原币成本单价的四位小数', async () => {
  const html = await renderToString(h(HoldingsSummary, {
    holdings: [{ ...row, currency: 'USD', cost_per_share: '1.2345', market_value: null,
      holding_gain: null, holding_gain_pct: null, cumulative_gain_pct: null }],
    totals: { shares: '1.0000', remaining_cost: null, market_value: null, holding_gain: null,
      holding_gain_pct: null, total_gain: null, cumulative_gain_pct: null, missing_price: 1, missing_fx: 1 },
    annualizedReturn: null,
  }))
  assert.match(html, /1 行缺价、1 行缺汇率/)
  assert.match(html, /1\.2345 USD/)
  assert.doesNotMatch(html, /¥0\.00|现金流样本不足/)
})
