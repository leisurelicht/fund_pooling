import assert from 'node:assert/strict'
import test from 'node:test'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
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

test('统一入口保留资产详情别名、特殊代码、持仓和流水分页参数', async t => {
  const calls = captureRequests(t)
  assert.equal(api.fetchAsset, api.fetchAssetDetail)
  await api.fetchAsset('000001')
  await api.fetchAssetDetail('A/B')
  assert.equal(api.searchAssets, undefined)
  assert.equal(api.createAsset, undefined)
  assert.equal(api.fetchAssetPrices, undefined)
  assert.equal(api.fetchFxRates, undefined)
  await api.fetchSummary()
  await api.fetchPositions({ group: 'channel' })
  await api.fetchPending({ asset_code: 'ABC' })
  assert.deepEqual(calls.map(call => call.path), [
    '/portfolio/assets/000001/',
    '/portfolio/asset-detail/?code=A%2FB',
    '/portfolio/summary/',
    '/portfolio/positions/?group=channel',
    '/portfolio/transactions/?page_size=5&asset_code=ABC&status=pending',
  ])
})

test('删除交易使用版本和回执请求头', async t => {
  const calls = captureRequests(t)
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { delete globalThis.document })
  const receipt = await api.deleteTransaction(42, 'reviewed-version', true)
  assert.deepEqual(calls.map(({ method, path }) => [method, path]), [
    ['DELETE', '/portfolio/transactions/42/'],
  ])
  const [deletion] = calls
  assert.equal(deletion.headers.get('X-Transaction-Version'), 'reviewed-version')
  assert.equal(deletion.headers.get('Prefer'), 'return=representation')
  assert.deepEqual(receipt, { id: 42 })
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

test('独立定投接口保留查询筛选、幂等键和更新版本', async t => {
  const sips = await server.ssrLoadModule('/src/api/sips.ts')
  assert.equal(api.fetchSipPlans, undefined)
  assert.equal(api.createSipPlan, undefined)
  assert.equal(api.updateSipPlan, undefined)
  const calls = captureRequests(t)
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { delete globalThis.document })
  const terms = { asset_code: 'ABC', channel_id: 1, amount: '100.00' }
  await sips.fetchSipPlans()
  await sips.fetchSipPlans({ asset_code: 'A/B', channel_id: 1, locate: 42 })
  await sips.createSipPlan(terms, 'request-key')
  await sips.updateSipPlan(42, { status: 'paused' }, 'latest-version')
  assert.deepEqual(calls.map(({ method, path }) => [method, path]), [
    ['GET', '/sips/'],
    ['GET', '/sips/?asset_code=A%2FB&channel_id=1&locate=42'],
    ['POST', '/sips/'],
    ['PATCH', '/sips/42/'],
  ])
  const [, , created, updated] = calls
  assert.deepEqual(JSON.parse(created.body), terms)
  assert.equal(created.headers.get('Idempotency-Key'), 'request-key')
  assert.deepEqual(JSON.parse(updated.body), { status: 'paused' })
  assert.equal(updated.headers.get('X-SIP-Plan-Version'), 'latest-version')
})
