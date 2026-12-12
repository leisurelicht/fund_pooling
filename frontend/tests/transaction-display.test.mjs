import assert from 'node:assert/strict'
import test from 'node:test'
import { money, originalMoney, shareCount, unitPrice } from '../src/components/shared/numberDisplay.ts'
import { missingShares } from '../src/components/transactions/transactionDisplay.ts'

test('流水保留原币、千分位和分位，大额金额及份额的小数不丢精度', () => {
  assert.equal(originalMoney('1234567.89', 'USD'), '1,234,567.89 USD')
  assert.equal(originalMoney('9999999999999999.99', 'CNY'), '9,999,999,999,999,999.99 元')
  assert.equal(originalMoney('0.00', 'USD'), '0.00 USD')
  assert.equal(money('-12345.67'), '-¥12,345.67')
  assert.equal(shareCount('-99999999999999.9999'), '-99,999,999,999,999.9999')
  assert.equal(unitPrice('1.0040', 'USD'), '1.0040 USD')
})

test('待确认显示待定，终态的未知份额保留实际成交情况', () => {
  assert.equal(missingShares({ status: 'pending' }), '待定')
  assert.equal(missingShares({ status: 'failed' }), '未成交')
  assert.equal(missingShares({ status: 'voided', confirmed_amount: null }), '未成交')
  assert.equal(missingShares({ status: 'voided', confirmed_amount: '50.00' }), '—')
})
