import assert from 'node:assert/strict'
import test from 'node:test'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer({ userId: 1 })
const api = await server.ssrLoadModule('/src/api/portfolio.ts')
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

test('持仓入口支持资产详情、特殊代码和持仓筛选，交易与行情同步使用独立入口', async t => {
  const calls = captureRequests(t)
  await api.fetchAssetDetail('000001')
  await api.fetchAssetDetail('sync')
  assert.equal(api.clearData, undefined)
  assert.equal(api.fetchDataStats, undefined)
  assert.equal(api.fetchPerformance, undefined)
  assert.equal(api.syncQuotes, undefined)
  assert.equal(api.syncPrices, undefined)
  assert.equal(api.fetchSyncStatus, undefined)
  await api.fetchAssetDetail('A/B')
  assert.equal(api.searchAssets, undefined)
  assert.equal(api.createAsset, undefined)
  assert.equal(api.fetchAssetPrices, undefined)
  assert.equal(api.fetchFxRates, undefined)
  await api.fetchSummary()
  await api.fetchPositions({ group: 'channel' })
  assert.equal(api.fetchPending, undefined)
  assert.equal(api.createTransaction, undefined)
  assert.equal(api.fetchHoldingOptions, undefined)
  assert.equal(api.exportTransactions, undefined)
  assert.deepEqual(calls.map(call => call.path), [
    '/portfolio/assets/000001/',
    '/portfolio/assets/sync/',
    '/portfolio/asset-detail/?code=A%2FB',
    '/portfolio/summary/',
    '/portfolio/positions/?group=channel',
  ])
})

test('快照重算通过独立接口提交起止日期', async t => {
  const snapshots = await server.ssrLoadModule('/src/api/snapshots.ts')
  assert.equal(api.recalculateSnapshots, undefined)
  const calls = captureRequests(t)
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { delete globalThis.document })
  const range = { from_date: '2026-12-01', to_date: '2026-12-10' }
  await snapshots.recalculateSnapshots(range)
  const [call] = calls
  assert.equal(call.path, '/snapshots/recalculate/')
  assert.equal(call.method, 'POST')
  assert.deepEqual(JSON.parse(call.body), range)
  assert.equal(call.headers.get('X-CSRFToken'), 'test')
})

test('定投登记携带幂等键，核对、放弃和确认只用服务端编号，编辑仍用版本', async t => {
  const sips = await server.ssrLoadModule('/src/api/sips.ts')
  const { session } = await server.ssrLoadModule('/src/auth/session.ts')
  assert.equal(api.fetchSipPlans, undefined)
  assert.equal(api.createSipPlan, undefined)
  assert.equal(api.updateSipPlan, undefined)
  const calls = captureRequests(t)
  globalThis.document = { cookie: 'csrftoken=test' }
  session.user = { id: 7 }
  t.after(() => { session.user = null; delete globalThis.document })
  const terms = { asset_code: 'ABC', channel_id: 1, amount: '100.00' }
  await sips.fetchSipPlans()
  await sips.fetchSipPlans({ asset_code: 'A/B', channel_id: 1, locate: 42 })
  await sips.registerSipCreate(terms, 'request-key')
  await sips.fetchSipCreateRequests()
  await sips.fetchSipCreateRequest('issued-id')
  await sips.cancelSipCreate('other-id')
  await sips.createSipPlan('issued-id')
  await sips.updateSipPlan(42, { status: 'paused' }, 'latest-version')
  assert.deepEqual(calls.map(({ method, path }) => [method, path]), [
    ['GET', '/sips/'],
    ['GET', '/sips/?asset_code=A%2FB&channel_id=1&locate=42'],
    ['POST', '/sips/create-requests/'],
    ['GET', '/sips/create-requests/'],
    ['GET', '/sips/create-requests/issued-id/'],
    ['DELETE', '/sips/create-requests/other-id/'],
    ['POST', '/sips/'],
    ['PATCH', '/sips/42/'],
  ])
  const [, , registration, list, status, cancel, created, updated] = calls
  for (const { headers, method } of calls) {
    assert.equal(headers.get('X-User-Id'), '7')
    if (method !== 'GET') assert.equal(headers.get('X-CSRFToken'), 'test')
  }
  assert.deepEqual(JSON.parse(registration.body), terms)
  assert.equal(registration.headers.get('Idempotency-Key'), 'request-key')
  assert.equal(list.cache, 'no-store')
  assert.equal(status.cache, 'no-store')
  assert.equal(cancel.body, undefined)
  assert.deepEqual(JSON.parse(created.body), { request_id: 'issued-id' })
  assert.equal(created.headers.has('Idempotency-Key'), false)
  assert.deepEqual(JSON.parse(updated.body), { status: 'paused' })
  assert.equal(updated.headers.get('X-SIP-Plan-Version'), 'latest-version')
})

test('四个账本入口共用页面账号，交易与计划的版本请求头保持独立', async t => {
  const { session } = await server.ssrLoadModule('/src/auth/session.ts')
  const transactions = await server.ssrLoadModule('/src/api/transactions.ts')
  const sips = await server.ssrLoadModule('/src/api/sips.ts')
  const snapshots = await server.ssrLoadModule('/src/api/snapshots.ts')
  const calls = captureRequests(t)
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { session.user = null; delete globalThis.document })
  session.user = { id: 13 }
  await api.fetchPositions()
  await api.fetchAssetDetail('ABC')
  await transactions.updateTransaction(3, { amount: '500' }, 'order-v1')
  await sips.updateSipPlan(8, { status: 'paused' }, 'plan-v2')
  await snapshots.recalculateSnapshots({ from_date: '2026-11-17', to_date: '2026-11-18' })
  await snapshots.fetchSnapshotRebuild()
  assert.equal(calls.length, 6)
  assert.equal(calls.at(-1).path, '/snapshots/rebuild-status/')
  assert.ok(calls.every(call => call.headers.get('X-User-Id') === '13'))
  assert.equal(calls[2].headers.get('X-Transaction-Version'), 'order-v1')
  assert.equal(calls[3].headers.get('X-SIP-Plan-Version'), 'plan-v2')
  session.user = { id: 14 }
  await api.fetchSummary()
  assert.equal(calls.at(-1).headers.get('X-User-Id'), '14')
})
