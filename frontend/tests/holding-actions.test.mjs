import assert from 'node:assert/strict'
import test from 'node:test'
import { createRequestId } from '../src/utils/requestId.ts'
import { actionPayload, suggestedRate } from '../src/components/overview/holdingAction.ts'

const otc = {
  asset_code: '160001', asset_name: 'LOF', channel_id: 17, channel_name: '证券账户',
  venue: 'otc', currency: 'USD', valuation_fx_rate: '7.050000',
}
const exchange = { ...otc, venue: 'exchange' }
const fields = {
  date: '2026-01-07', amount: '15.27', shares: '2.0000', nav: '7.6350',
  rate: '7.123456', notes: '对照回单',
}

test('现金分红提交选中的场所、用户修改的汇率及原币金额', () => {
  const payload = actionPayload('cash_dividend', exchange, fields, 'retry-id')
  assert.deepEqual(payload, {
    type: 'cash_dividend', asset_code: '160001', channel_id: 17, venue: 'exchange',
    trade_date: fields.date, fx_rate: '7.123456', amount: '15.27', shares: '0',
    notes: fields.notes, client_request_id: 'retry-id',
  })
})

test('同渠道场外红利再投保留平台净值及份额', () => {
  const payload = actionPayload('reinvest_dividend', otc, fields, 'id')
  assert.deepEqual([payload.venue, payload.shares, payload.nav, payload.amount],
    ['otc', '2.0000', '7.6350', '15.27'])
})

test('无现金份额调整只提交有符号增量，人民币汇率固定', () => {
  const row = { ...exchange, currency: 'CNY' }
  const payload = actionPayload('share_adjustment', row, { ...fields, shares: '-2.35' }, 'id')
  assert.deepEqual([payload.amount, payload.shares, payload.fx_rate], ['0', '-2.35', '1'])
  assert.equal('nav' in payload, false)
})

test('外币建议值来自估值日，缺失时留空供手填', () => {
  assert.equal(suggestedRate(otc), '7.050000')
  assert.equal(suggestedRate({ ...otc, valuation_fx_rate: null }), '')
  assert.equal(suggestedRate({ ...otc, currency: 'CNY' }), '1')
})

test('HTTP 局域网环境也能为每次录入生成独立的幂等键', () => {
  const descriptor = Object.getOwnPropertyDescriptor(crypto, 'randomUUID')
  Object.defineProperty(crypto, 'randomUUID', { value: undefined, configurable: true })
  try {
    const id = createRequestId()
    assert.match(id, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/)
    assert.notEqual(createRequestId(), id)
  } finally {
    if (descriptor) Object.defineProperty(crypto, 'randomUUID', descriptor)
    else delete crypto.randomUUID
  }
})
