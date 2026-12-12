import assert from 'node:assert/strict'
import test from 'node:test'
import { frequencyLabel, planMoney } from '../src/components/sips/planDisplay.ts'

test('每日、每周、双周和每月使用扣款周期的中文文案', () => {
  assert.equal(frequencyLabel({ frequency: 'daily', deduction_day: null }), '每日')
  for (const [index, day] of [...'一二三四五六日'].entries()) {
    assert.equal(frequencyLabel({ frequency: 'weekly', deduction_day: index + 1 }), `每周${day}`)
    assert.equal(frequencyLabel({ frequency: 'biweekly', deduction_day: index + 1 }), `双周${day}`)
  }
  assert.equal(frequencyLabel({ frequency: 'monthly', deduction_day: 28 }), '每月28日')
})

test('每期、累计金额保留计划原币、千位与两位小数', () => {
  assert.equal(planMoney('0.00', 'CNY'), '¥0.00')
  assert.equal(planMoney('1234.50', 'CNY'), '¥1,234.50')
  assert.equal(planMoney('9999999999999999.99', 'USD'), '9,999,999,999,999,999.99 USD')
})
