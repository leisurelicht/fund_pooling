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
  await api.fetchSummary()
  await api.fetchPositions({ group: 'channel' })
  await api.fetchChannels({ include_archived: '0' })
  await api.fetchPending({ asset_code: 'ABC' })
  assert.deepEqual(calls.map(call => call.path), [
    '/portfolio/assets/000001/',
    '/portfolio/asset-detail/?code=A%2FB',
    '/portfolio/summary/',
    '/portfolio/positions/?group=channel',
    '/portfolio/channels/?include_archived=0',
    '/portfolio/transactions/?page_size=5&asset_code=ABC&status=pending',
  ])
})

test('价格区间对普通代码走子路由，对特殊代码精确传参', async t => {
  const calls = captureRequests(t)
  const params = { kind: 'close', from: '0001-01-01', to: '2026-01-31' }
  await api.fetchAssetPrices('sync', params)
  await api.fetchAssetPrices('A/prices', params)
  await api.fetchAssetPrices('..', params)
  await api.fetchAssetPrices('A +&?#', params)
  const tail = 'kind=close&from=0001-01-01&to=2026-01-31'
  assert.deepEqual(calls.map(call => call.path), [
    '/portfolio/assets/sync/prices/?' + tail,
    '/portfolio/asset-detail/prices/?code=A%2Fprices&' + tail,
    '/portfolio/asset-detail/prices/?code=..&' + tail,
    '/portfolio/asset-detail/prices/?code=A+%2B%26%3F%23&' + tail,
  ])
})

test('手工报价普通及特殊代码保留精度、CSRF 和删除键，历史列表独立于图表', async t => {
  const calls = captureRequests(t)
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { delete globalThis.document })
  const body = { date: '2024-02-29', kind: 'iopv', price: '99999999.9999' }
  for (const code of ['sync', 'A/prices +&']) {
    await api.createAssetPrice(code, body)
    await api.deleteAssetPrice(code, { ...body, source: 'manual' })
  }
  await api.fetchAssetPriceList('A/prices +&', { from: '2024-01-31', to: '2024-02-29' })
  assert.deepEqual(calls.map(({ method, path }) => [method, path]), [
    ['POST', '/portfolio/assets/sync/prices/'],
    ['DELETE', '/portfolio/assets/sync/prices/?date=2024-02-29&kind=iopv'],
    ['POST', '/portfolio/asset-detail/prices/?code=A%2Fprices+%2B%26'],
    ['DELETE', '/portfolio/asset-detail/prices/?code=A%2Fprices+%2B%26&date=2024-02-29&kind=iopv'],
    ['GET', '/portfolio/asset-detail/price-list/?code=A%2Fprices+%2B%26&from=2024-01-31&to=2024-02-29'],
  ])
  for (const call of calls.slice(0, 4)) {
    assert.equal(call.headers.get('X-CSRFToken'), 'test')
    if (call.method === 'POST') assert.deepEqual(JSON.parse(call.body), body)
    else assert.equal(call.body, undefined)
  }
})

test('定投、快照和删除交易保留请求体、幂等键、版本和回执请求头', async t => {
  const calls = captureRequests(t)
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { delete globalThis.document })
  const terms = { asset_code: 'ABC', channel_id: 1, amount: '100.00' }
  const range = { from_date: '2026-12-01', to_date: '2026-12-10' }
  await api.createSipPlan(terms, 'request-key')
  await api.recalculateSnapshots(range)
  const receipt = await api.deleteTransaction(42, 'reviewed-version', true)
  assert.deepEqual(calls.map(({ method, path }) => [method, path]), [
    ['POST', '/portfolio/sip-plans/'],
    ['POST', '/portfolio/snapshots/recalculate/'],
    ['DELETE', '/portfolio/transactions/42/'],
  ])
  const [plan, snapshot, deletion] = calls
  assert.deepEqual(JSON.parse(plan.body), terms)
  assert.equal(plan.headers.get('Idempotency-Key'), 'request-key')
  assert.deepEqual(JSON.parse(snapshot.body), range)
  assert.equal(deletion.headers.get('X-Transaction-Version'), 'reviewed-version')
  assert.equal(deletion.headers.get('Prefer'), 'return=representation')
  assert.deepEqual(receipt, { id: 42 })
})
