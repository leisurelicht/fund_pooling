import assert from 'node:assert/strict'
import test from 'node:test'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { default: Card } = await server.ssrLoadModule('/src/components/settings/DataSourceCard.vue')
const { session } = await server.ssrLoadModule('/src/auth/session.ts')
const prefs = { theme: 'light', green_up: false, price_sync_enabled: true, fx_sync_enabled: true }
const empty = { has_price_targets: true, price_synced_at: null, fx_synced_at: null, last_sync_failures: [] }
const defaults = { ...prefs, ...empty }
const statusPath = '/api/quote-sync/status/'
const preferencesPath = '/api/preferences/'
const failures = [
  { code: '002000', kind: 'nav', date: '2026-11-20', reason: '净值未披露' },
  { code: '002000', kind: 'close', date: '2026-11-19', reason: '缺少收盘价' },
  { code: 'USD/CNY', kind: 'fx', date: '2026-11-18', reason: '缺少报价' },
]
const partial = { ...empty, last_sync_failures: failures, price_synced_at: '2026-11-21T16:03:47Z' }
const result = {
  price: { success: 3, failed: 1, failures: failures.slice(0, 2) },
  fx: { success: 0, failed: 1 }, as_of: '2026-11-21T16:03:47Z',
}

async function setup(t, responses, run) {
  session.user = { id: 7 }
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { session.user = null; delete globalThis.document })
  const calls = []
  t.mock.method(globalThis, 'fetch', (path, { method, headers, body, cache }) => {
    if (path === statusPath) assert.equal(cache, 'no-store')
    assert.equal(headers.get('X-User-Id'), '7')
    calls.push([method, path, body && JSON.parse(body), headers.get('X-CSRFToken')])
    const response = responses.shift()
    if (response instanceof Error) throw response
    return response instanceof Response ? response : Response.json(response)
  })
  let card
  const html = await renderToString(h({
    ...Card,
    async setup(props, ctx) {
      card = Card.setup(props, ctx)
      await card.perform('load')
      await run?.(card)
      return card
    },
  }))
  return { html, calls, card }
}

test('空仓且无待补价格时，首次加载和立即同步后仅价格行显示无需同步', async t => {
  const status = { ...empty, has_price_targets: false }
  const skipped = { ...result, price: { success: 0, failed: 0, failures: [] } }
  const { html } = await setup(t, [status, prefs, skipped, status], async card => {
    assert.equal(card.settings.value.has_price_targets, false)
    await card.perform('sync')
  })
  assert.match(html, /价格同步.*暂无持仓，无需同步.*汇率同步.*从未同步/s)
  assert.equal(html.match(/从未同步/g).length, 1)
})

test('首次进入数据源，显示两个已开启的开关、未同步状态和外币折算提醒', async t => {
  const { html } = await setup(t, [empty, prefs])
  for (const label of ['价格同步', '汇率同步']) {
    assert.ok(html.includes(`aria-label="${label}" aria-checked="true"`))
  }
  assert.equal(html.match(/从未同步/g).length, 2)
  assert.match(html, /外币资产无法折算/)
  assert.doesNotMatch(html, /同步失败清单/)
})

test('切换开关仅提交一个布尔字段，保存期间不重复写入或同步', async t => {
  const fxOnly = { ...prefs, price_sync_enabled: false }
  const off = { ...fxOnly, fx_sync_enabled: false }
  const { html, calls } = await setup(t, [empty, prefs, fxOnly, off], async card => {
    await Promise.all([card.perform('price'), card.perform('sync'), card.perform('price')])
    assert.deepEqual(card.settings.value, { ...fxOnly, ...empty })
    await card.perform('fx')
  })
  assert.deepEqual(calls, [
    ['GET', statusPath, undefined, null],
    ['GET', preferencesPath, undefined, null],
    ['PATCH', preferencesPath, { price_sync_enabled: false }, 'test'],
    ['PATCH', preferencesPath, { fx_sync_enabled: false }, 'test'],
  ])
  assert.equal(html.match(/aria-checked="false"/g).length, 2)
  assert.match(html, /同步已关闭/)
})

test('立即同步后刷新两类数据源，按资产只数展示结果，按日期逐项列出失败', async t => {
  const { html, calls } = await setup(t, [empty, prefs, result, partial], async card => {
    const pending = card.perform('sync')
    assert.equal(card.busy.value, 'sync')
    await Promise.all([pending, card.perform('fx'), card.perform('sync')])
  })
  assert.deepEqual(calls, [
    ['GET', statusPath, undefined, null],
    ['GET', preferencesPath, undefined, null],
    ['POST', '/api/quote-sync/', undefined, 'test'],
    ['GET', statusPath, undefined, null],
  ])
  assert.match(html, /价格成功 3 只 \/ 失败 1 只/)
  assert.match(html, /汇率成功 0 对 \/ 失败 1 对/)
  assert.match(html, /同步失败（2026-11-20）.*更新至 2026-11-22 00:03/s)
  assert.match(html, /汇率同步.*同步失败（2026-11-18）.*外币资产无法折算/s)
  const items = html.match(/<li\b[^>]*>.*?<\/li>/gs)
  assert.equal(items.length, 3)
  for (const { code, date, reason } of failures) {
    assert.ok(items.some(item => item.includes(code) && item.includes(date) && item.includes(reason)))
  }
})

test('同步成功后读取失败，保留结果并只重试 GET，恢复后移除旧失败和折算提醒', async t => {
  const success = { ...result, price: { success: 1, failed: 0, failures: [] }, fx: { success: 1, failed: 0 } }
  const repaired = { ...empty, price_synced_at: result.as_of, fx_synced_at: result.as_of }
  const { html, calls, card } = await setup(t, [partial, prefs, success, new Response(null, { status: 503 }), repaired],
    card => card.perform('sync'))
  assert.match(html, /价格成功 1 只.*失败 0 只/)
  assert.match(html, /数据源设置加载失败.*重试/s)
  assert.equal(card.settings.value, null)
  await card.perform('load')
  assert.equal(card.loadError.value, false)
  assert.deepEqual(card.settings.value, { ...prefs, ...repaired })
  assert.deepEqual(card.result.value, success)
  assert.deepEqual(calls.map(row => row[0]), ['GET', 'GET', 'POST', 'GET', 'GET'])
  const restored = await setup(t, [repaired, prefs])
  assert.doesNotMatch(restored.html, /同步失败|外币资产无法折算/)
})

test('保存被拒显示原文，响应中断后核对服务端状态，均不自动重发写操作', async t => {
  const changed = { ...prefs, fx_sync_enabled: false }
  const responses = [
    empty, prefs, Response.json({ detail: '无权修改' }, { status: 403 }), prefs,
    new Error('断开'), changed, new Response(null, { status: 503 }), empty,
  ]
  const { card, calls } = await setup(t, responses)
  await card.perform('price')
  assert.equal(card.actionError.value, '无权修改')
  assert.deepEqual(card.settings.value, defaults)
  await card.perform('fx')
  assert.match(card.actionError.value, /核对开关/)
  assert.deepEqual(card.settings.value, { ...changed, ...empty })
  await card.perform('sync')
  assert.match(card.actionError.value, /未收到同步结果/)
  assert.equal(card.result.value, null)
  assert.deepEqual(calls.map(row => row[0]), ['GET', 'GET', 'PATCH', 'GET', 'PATCH', 'GET', 'POST', 'GET'])
})

test('偏好加载失败时不使用默认开关发起同步，重试后合并独立状态', async t => {
  const { card, calls, html } = await setup(t, [
    partial, new Response(null, { status: 503 }), partial, { ...prefs, green_up: true },
  ])
  assert.match(html, /数据源设置加载失败/)
  assert.equal(card.settings.value, null)
  await card.perform('load')
  assert.equal(card.settings.value.green_up, true)
  assert.deepEqual(card.settings.value.last_sync_failures, failures)
  assert.deepEqual(calls.map(row => row[1]), [statusPath, preferencesPath, statusPath, preferencesPath])
  assert.ok(calls.every(row => row[0] === 'GET'))
})

test('状态时间无效时显示重试入口，重新读取成功后再显示同步时间', async t => {
  const { card, html, calls } = await setup(t, [{ ...empty, fx_synced_at: 'invalid' }, prefs, partial])
  assert.match(html, /数据源设置加载失败/)
  assert.equal(card.settings.value, null)
  await card.perform('load')
  assert.equal(card.settings.value.price_synced_at, partial.price_synced_at)
  assert.deepEqual(calls.map(row => row[0]), ['GET', 'GET', 'GET'])
})

test('同步回执缺少汇率结果时只读取最新状态，不重复提交或展示不完整统计', async t => {
  const { card, html, calls } = await setup(t, [empty, prefs, { price: result.price }, partial],
    card => card.perform('sync'))
  assert.match(html, /未收到同步结果/)
  assert.doesNotMatch(html, /价格成功/)
  assert.deepEqual(card.settings.value.last_sync_failures, failures)
  assert.deepEqual(calls.map(row => row[0]), ['GET', 'GET', 'POST', 'GET'])
})
