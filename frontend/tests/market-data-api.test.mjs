import assert from 'node:assert/strict'
import test from 'node:test'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer({ userId: 1 })
const api = await server.ssrLoadModule('/src/api/marketData.ts')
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

test('共享资产与汇率使用市场数据接口，持仓详情和行情同步各有独立入口', async t => {
  const calls = captureRequests(t)
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { delete globalThis.document })
  const fund = {
    code: '000001', name: '测试基金', type: 'index', market: 'CN', currency: 'CNY', is_listed: false,
  }
  const fx = { base: 'USD', quote: 'CNY', date: '2024-02-29', rate: '7.123456' }
  await api.searchAssets('A+B', 2)
  await api.createAsset(fund)
  await api.fetchFxRates({ base: 'USD', quote: 'CNY' })
  await api.createFxRate(fx)
  await api.deleteFxRate(fx)
  assert.deepEqual(calls.map(({ method, path }) => [method, path]), [
    ['GET', '/market-data/assets/?q=A%2BB&page=2'],
    ['POST', '/market-data/assets/'],
    ['GET', '/market-data/fx-rates/?base=USD&quote=CNY'],
    ['POST', '/market-data/fx-rates/'],
    ['DELETE', '/market-data/fx-rates/?date=2024-02-29&base=USD&quote=CNY'],
  ])
  assert.deepEqual(JSON.parse(calls[1].body), fund)
  assert.deepEqual(JSON.parse(calls[3].body), fx)
  assert.equal(api.fetchAssetDetail, undefined)
  assert.equal(api.syncQuotes, undefined)
  assert.equal(api.fetchSyncStatus, undefined)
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
    '/market-data/assets/sync/prices/?' + tail,
    '/market-data/prices/?code=A%2Fprices&' + tail,
    '/market-data/prices/?code=..&' + tail,
    '/market-data/prices/?code=A+%2B%26%3F%23&' + tail,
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
    ['POST', '/market-data/assets/sync/prices/'],
    ['DELETE', '/market-data/assets/sync/prices/?date=2024-02-29&kind=iopv'],
    ['POST', '/market-data/prices/?code=A%2Fprices+%2B%26'],
    ['DELETE', '/market-data/prices/?code=A%2Fprices+%2B%26&date=2024-02-29&kind=iopv'],
    ['GET', '/market-data/price-list/?code=A%2Fprices+%2B%26&from=2024-01-31&to=2024-02-29'],
  ])
  for (const call of calls.slice(0, 4)) {
    assert.equal(call.headers.get('X-CSRFToken'), 'test')
    if (call.method === 'POST') assert.deepEqual(JSON.parse(call.body), body)
    else assert.equal(call.body, undefined)
  }
})
