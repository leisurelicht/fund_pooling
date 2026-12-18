import assert from 'node:assert/strict'
import test from 'node:test'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer({ userId: 1 })
const api = await server.ssrLoadModule('/src/api/transactions.ts')
const base = (server.config.env.VITE_API_BASE ?? '/api').replace(/\/$/, '')

function captureRequests(t) {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.ok(url.startsWith(base))
    calls.push({ path: url.slice(base.length), ...options })
    return Response.json({ id: 42 })
  })
  return calls
}

test('流水、待确认、交易详情和录入辅助查询都使用交易入口', async t => {
  const calls = captureRequests(t)
  await api.fetchTransactions()
  await api.fetchTransactions({ asset_code: 'A/B', channel_id: '7', page: '2' })
  await api.fetchPending({ asset_code: 'ABC' })
  await api.fetchTransaction(42)
  await api.fetchHoldingOptions('2026-12-10')
  await api.fetchEntryRate('USD', '2026-12-10')
  await api.estimateConfirmation(42, '2026-12-10')
  assert.deepEqual(calls.map(c => c.path), [
    '/transactions/',
    '/transactions/?asset_code=A%2FB&channel_id=7&page=2',
    '/transactions/?page_size=5&asset_code=ABC&status=pending',
    '/transactions/42/',
    '/transactions/holding-options/?trade_date=2026-12-10',
    '/transactions/entry-rate/?currency=USD&trade_date=2026-12-10',
    '/transactions/42/confirm/?effective_application_date=2026-12-10',
  ])
  assert.ok(calls.every(c => c.method === 'GET'))
})

test('记账、补记定投、修改、确认、转移和撤销恢复都保留原始幂等键和版本', async t => {
  const calls = captureRequests(t)
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { delete globalThis.document })
  const order = { type: 'buy', asset_code: 'ABC', channel_id: 7, sip_plan_id: 8, client_request_id: 'entry' }
  const change = { notes: '实扣', amount: '25.00' }
  const confirm = { shares: '5.0000', nav: '5.0000', version: 'v2', client_request_id: 'confirm' }
  const transfer = { from_channel_id: 7, to_channel_id: 9, client_request_id: 'transfer' }
  const restore = { void_id: 37, original_version: 'v4', replacement_id: 43, decision: 'both', client_request_id: 'restore' }
  await api.createTransaction(order)
  await api.updateTransaction(42, change, 'v1')
  await api.confirmTransaction(42, confirm)
  await api.createTransfer(transfer)
  await api.voidTransaction(42, 'v3')
  await api.restoreTransaction(42, restore)
  assert.deepEqual(calls.map(c => [c.method, c.path, JSON.parse(c.body)]), [
    ['POST', '/transactions/', order],
    ['PATCH', '/transactions/42/', change],
    ['POST', '/transactions/42/confirm/', confirm],
    ['POST', '/transactions/transfer/', transfer],
    ['POST', '/transactions/42/void/', { version: 'v3' }],
    ['POST', '/transactions/42/restore/', restore],
  ])
  assert.equal(calls[1].headers.get('X-Transaction-Version'), 'v1')
  assert.ok(calls.every(c => c.headers.get('X-CSRFToken') === 'test'))
})

test('删除交易使用版本和回执请求头', async t => {
  const calls = captureRequests(t)
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { delete globalThis.document })
  const receipt = await api.deleteTransaction(42, 'reviewed-version')
  assert.deepEqual(calls.map(({ method, path }) => [method, path]), [
    ['DELETE', '/transactions/42/'],
  ])
  const [deletion] = calls
  assert.equal(deletion.headers.get('X-Transaction-Version'), 'reviewed-version')
  assert.equal(deletion.headers.get('Prefer'), 'return=representation')
  assert.deepEqual(receipt, { id: 42 })
})
