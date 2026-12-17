import assert from 'node:assert/strict'
import test from 'node:test'
import { effectScope } from 'vue'
import { createTestServer } from './helpers/vite.mjs'
import { rowActions, reviewedAction, transactionActions } from '../src/components/transactions/actions.ts'

const server = await createTestServer()
const { useTransactionActions } = await server.ssrLoadModule('/src/composables/useTransactionActions.ts')
const { session } = await server.ssrLoadModule('/src/auth/session.ts')
const { ledgerReceipt, ledgerRevision } = await server.ssrLoadModule('/src/stores/ledger.ts')
const debit = { id: 42, type: 'buy', venue: 'otc', status: 'pending', source: 'sip' }

function actions(t) {
  const scope = effectScope()
  session.user = { id: 7 }
  const refresh = t.mock.fn(async () => {})
  const state = scope.run(() => useTransactionActions(refresh))
  t.after(() => {
    scope.stop()
    session.user = null
  })
  return { ...state, refresh }
}

test('手动交易、定投和分次赎回使用独立操作标识，展示文案不参与判断', () => {
  assert.deepEqual(rowActions(debit), ['editDebit', 'void', 'confirm', 'history'])
  assert.deepEqual(rowActions({ ...debit, source: 'manual' }), ['edit', 'delete', 'confirm'])
  assert.deepEqual(rowActions({ ...debit, status: 'voided' }), ['history'])
  assert.deepEqual(rowActions({ ...debit, status: 'voided', restorable_void_id: 12 }), ['restore', 'history'])
  assert.deepEqual(rowActions({ ...debit, status: 'confirmed' }), ['receipt', 'reverse'])
  assert.deepEqual(rowActions({ ...debit, status: 'failed' }), ['receipt'])
  const sale = { ...debit, source: 'manual', type: 'sell', confirmed_shares: '2.0000' }
  assert.deepEqual(rowActions(sale), ['receipt', 'completeRedemption'])
  assert.equal(transactionActions.completeRedemption.label, '登记剩余结果')
  assert.equal(reviewedAction(sale, 'confirm'), 'completeRedemption')
  assert.equal(reviewedAction(sale, 'edit'), null)
  assert.equal(reviewedAction({ ...sale, status: 'confirmed' }, 'completeRedemption'), 'receipt')
})

test('待确认扣款已成交时不把作废变成撤销，失效流水和状态变化均刷新列表', async t => {
  const state = actions(t)
  const posted = { ...debit, status: 'confirmed' }
  const request = t.mock.method(globalThis, 'fetch', async () => Response.json(posted))
  await state.openAction(42, 'void')
  assert.equal(state.selected.value, null)
  assert.match(state.actionError.value, /状态已更新/)
  await state.openAction(42, 'confirm')
  assert.equal(state.selected.value.dialog, 'receipt')
  request.mock.mockImplementation(async () => Response.json({}, { status: 404 }))
  await state.openAction(42, 'history')
  assert.equal(state.selected.value, null)
  assert.match(state.actionError.value, /已删除/)
  assert.equal(state.refresh.mock.callCount(), 2)
})

test('重复点击只读一次，切换账号后迟到的确认窗口和回执都不进入新账本', async t => {
  const state = actions(t)
  const delayed = Promise.withResolvers()
  const request = t.mock.method(globalThis, 'fetch', () => delayed.promise)
  const first = state.openAction(42, 'confirm')
  await state.openAction(42, 'void')
  assert.equal(request.mock.callCount(), 1)
  session.user = { id: 8 }
  delayed.resolve(Response.json(debit))
  await first
  state.confirmed(debit)
  assert.equal(state.selected.value, null)
  assert.equal(ledgerReceipt.value, null)
  assert.equal(ledgerRevision.value, 0)
  assert.equal(state.opening.value, false)
})

test('同一账本恢复定投后只发布一次回执，快照重算区间原样保留', async t => {
  const state = actions(t)
  t.mock.method(globalThis, 'fetch', async () => Response.json({ ...debit, status: 'voided', restorable_void_id: 12 }))
  await state.openAction(42, 'restore')
  assert.equal(state.selected.value.dialog, 'reversal')
  const receipt = { ...debit, recalculate_ranges: [{ from_date: '2026-11-17', to_date: '2026-11-20' }] }
  state.confirmed(receipt)
  state.confirmed(receipt)
  assert.equal(state.selected.value, null)
  assert.deepEqual(ledgerReceipt.value, receipt)
  assert.equal(ledgerRevision.value, 1)
})
