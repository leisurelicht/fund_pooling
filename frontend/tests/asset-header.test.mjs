import assert from 'node:assert/strict'
import test from 'node:test'
import { premiumPercent } from '../src/components/asset-detail/premiumPercent.ts'

test('折溢价对正负半个基点对称舍入，小于半个基点显示平价', () => {
  assert.equal(premiumPercent('2.3500', '2.3450'), '+0.21%')
  assert.equal(premiumPercent('2.0001', '2.0000'), '+0.01%')
  assert.equal(premiumPercent('1.9999', '2.0000'), '-0.01%')
  assert.equal(premiumPercent('3.9999', '4.0000'), '0.00%')
  assert.equal(premiumPercent('1.0000', '1.0000'), '0.00%')
})

test('缺少任一报价或净值为零时无法计算，合法极值保留精度', () => {
  assert.equal(premiumPercent(undefined, '1.0000'), '—')
  assert.equal(premiumPercent('1.0000', undefined), '—')
  assert.equal(premiumPercent('1.0000', '0.0000'), '—')
  assert.equal(premiumPercent('0.0000', '1.0000'), '-100.00%')
  assert.equal(premiumPercent('99999999.9999', '0.0001'), '+99999999999800.00%')
})
