import assert from 'node:assert/strict'
import test from 'node:test'
import { frequencyLabel, planMoney, postponementLabel, progressLabel, skipLabel } from '../src/components/sips/planDisplay.ts'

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

test('待确认占名额，超目标时仍能看见实际完成和剩余待确认笔数', () => {
  const plan = { end_type: 'by_count', end_count: 12, confirmed_count: 11, pending_count: 1 }
  assert.equal(progressLabel(plan), '11/12 期已确认，1 笔待确认')
  assert.equal(progressLabel({ ...plan, confirmed_count: 13 }), '目标 12 期，实际完成 13 期，1 笔待确认')
  assert.equal(progressLabel({ ...plan, confirmed_count: 13, pending_count: 0 }), '目标 12 期，实际完成 13 期')
  assert.equal(progressLabel({ ...plan, end_type: 'by_date' }), '')
})

test('以服务端原定日标注顺延、跳过和跨期休市；每日或失效的历史提示留空', () => {
  const plan = {
    frequency: 'weekly', next_scheduled_date: '2026-12-19', next_deduction_date: '2026-12-21',
    current_postponement: { scheduled: '2026-12-12', execution: '2026-12-14' },
    show_last_skip: true, last_skip_scheduled_date: '2026-12-05',
  }
  assert.equal(postponementLabel(plan), '12-12 顺延至 12-14')
  assert.equal(postponementLabel({ ...plan, current_postponement: null }), '')
  assert.equal(postponementLabel({ ...plan, next_deduction_date: null }), '12-12 顺延至 12-14')
  assert.equal(postponementLabel({ ...plan, frequency: 'daily' }), '')
  for (const [reason, label] of [
    ['domestic_holiday', '12-05 本期跳过'],
    ['overseas_holiday', '12-05 本期跳过（海外休市）'],
    ['postpone_exceeded', '12-05 休市，未执行'],
  ]) {
    const skipped = { ...plan, last_skip_reason: reason }
    assert.equal(skipLabel(skipped), label)
    assert.equal(skipLabel({ ...skipped, show_last_skip: false }), '')
    assert.equal(skipLabel({ ...skipped, frequency: 'daily' }), '')
  }
})

test('定投缺汇率时提示未生成扣款记录，补记后隐藏提示', () => {
  for (const frequency of ['daily', 'weekly']) {
    const plan = {
      frequency, last_skip_reason: 'fx_unavailable', last_skip_scheduled_date: '2026-11-16',
      show_last_skip: true,
    }
    assert.equal(skipLabel(plan), '11-16 缺少汇率，未生成扣款记录')
    assert.equal(skipLabel({ ...plan, show_last_skip: false }), '')
  }
})
