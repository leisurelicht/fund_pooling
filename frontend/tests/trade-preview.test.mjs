import assert from 'node:assert/strict'
import test from 'node:test'
import { tradePreview } from '../src/components/overview/tradePreview.ts'

const fields = { venue: 'exchange', shares: '', nav: '1', fee: '', amount: '' }
test('成交金额以十进制四舍五入到分，买入含费、卖出取毛额', () => {
  assert.equal(tradePreview('buy', { ...fields, shares: '1.005' }), '换算金额 1.01')
  assert.equal(tradePreview('buy', { ...fields, shares: '1.005', fee: '0.20' }), '换算金额 1.21')
  assert.equal(tradePreview('sell', { ...fields, shares: '1.005', fee: '0.20' }), '换算金额 1.01')
  assert.equal(tradePreview('buy', { ...fields, shares: '90071992547409.9999' }), '换算金额 90071992547410.00')
})
test('四位份额在中点向上取整，场外按净申购金额估算', () => {
  assert.equal(tradePreview('sell', { ...fields, nav: '32', amount: '0.84' }), '参考份额 0.0263')
  assert.equal(tradePreview('buy', { ...fields, venue: 'otc', nav: '32', amount: '1', fee: '0.16' }), '参考份额 0.0263')
})
test('无效价格、费用、负数或转换后超出数据库精度时隐藏预览', () => {
  for (const extra of [
    { shares: '-0.01' }, { amount: '-1' }, { shares: '1', fee: '-1' },
    { amount: '1', nav: '0' }, { amount: '1', fee: '2' },
    { shares: '1.12345' }, { shares: '99999999999999', nav: '99999999.9999' },
  ]) assert.equal(tradePreview('buy', { ...fields, ...extra }), '')
})
