import assert from 'node:assert/strict'
import test from 'node:test'
import { annualizedPercent } from '../src/components/shared/numberDisplay.ts'
import { cellValue, gainText, missingReason } from '../src/components/overview/positionDisplay.ts'

const foreign = {
  venue: 'otc', currency: 'USD', latest_price: '1.0040', price_date: '2026-12-09',
  valuation_fx_rate: null, market_value: null, cost_per_share: '0.9800',
}

test('沿用外币单位净值时保留四位小数；缺汇率只影响人民币估值', () => {
  assert.equal(cellValue(foreign, { key: 'latest_price', format: 'unitPrice' }), '1.0040 USD')
  assert.equal(cellValue(foreign, { key: 'cost_per_share', format: 'unitPrice' }), '0.9800 USD')
  assert.equal(cellValue(foreign, { key: 'market_value', format: 'money' }), '—')
  assert.equal(missingReason(foreign, 'latest_price'), undefined)
  assert.match(missingReason(foreign, 'market_value'), /缺少汇率/)
})

test('到期缺价与缺汇率可同时出现，场内行提示收盘价', () => {
  const expired = { ...foreign, venue: 'exchange', latest_price: null, price_date: null }
  assert.equal(cellValue(expired, { key: 'latest_price', format: 'unitPrice' }), '—')
  assert.equal(missingReason(expired, 'latest_price'), '暂无收盘价，点击填写')
  assert.match(missingReason(expired, 'market_value'), /收盘价.*缺少汇率/)
})

test('按资产分组时跨渠道持仓显示「多渠道」，单渠道显示渠道名', () => {
  const col = { key: 'channel_name', format: 'text' }
  assert.equal(cellValue({ channel_name: null }, col), '多渠道')
  assert.equal(cellValue({ channel_name: '直销' }, col), '直销')
})

test('三种手续费披露状态按接口原币金额和成交笔数展示', () => {
  const row = { currency: 'CNY' }
  const col = { key: 'fee_total', format: 'money' }
  for (const [fee_total, missing_fee_count, expected] of [
    ['5.00', 1, '已知 5.00 元（1 笔未提供）'],
    ['5.00', 0, '5.00 元'],
    [null, 3, '未提供（3 笔）'],
  ]) {
    assert.equal(cellValue({ ...row, fee_total, missing_fee_count }, col), expected)
  }
})

test('收益的正负号和箭头随涨跌变化，占比与零收益使用中性格式', () => {
  assert.equal(gainText('-1.10', 'pct'), '-1.10% ↓')
  assert.equal(gainText('1.10', 'pct'), '+1.10% ↑')
  assert.equal(gainText('0.00', 'pct'), '0.00%')
  assert.equal(gainText(null, 'pct'), '—')
  assert.equal(cellValue({ weight: '50.00' }, { key: 'weight', format: 'weight' }), '50.00%')
})

test('零成本、有效价格的收益率说明缺少的分母', () => {
  const row = { market_value: '100.00', latest_price: '10.0000', holding_gain_pct: null, cumulative_gain_pct: null }
  assert.match(missingReason(row, 'holding_gain_pct'), /剩余持仓成本为零/)
  assert.match(missingReason(row, 'cumulative_gain_pct'), /累计投入为零/)
})

test('按显示精度归零的收益不保留负号，大额已知费用保留分位和千位', () => {
  assert.equal(gainText('-0.00', 'pct'), '0.00%')
  assert.equal(gainText('-0.00', 'signedMoney'), '¥0.00')
  assert.equal(cellValue({ currency: 'CNY', fee_total: '1234.00', missing_fee_count: 0 },
    { key: 'fee_total', format: 'money' }), '1,234.00 元')
})

test('年化收益保留两位小数，超出浮点数范围时显示有限的科学计数值', () => {
  assert.equal(annualizedPercent(null), '—')
  assert.equal(annualizedPercent('12345.1050'), '12,345.11%')
  assert.equal(annualizedPercent('-0.1250'), '-0.13%')
  assert.equal(annualizedPercent('31415' + '0'.repeat(327) + '.0000'), '3.14E331%')
  assert.equal(annualizedPercent('9'.repeat(332) + '.9999'), '1.00E332%')
})
