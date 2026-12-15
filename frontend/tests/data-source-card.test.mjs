import assert from 'node:assert/strict'
import test from 'node:test'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { default: Card } = await server.ssrLoadModule('/src/components/settings/DataSourceCard.vue')
const defaults = {
  price_sync_enabled: true, fx_sync_enabled: true,
  price_synced_at: null, fx_synced_at: null, last_sync_failures: [],
}
const failures = [
  { code: '002000', kind: 'nav', date: '2026-11-20', reason: '净值未披露' },
  { code: '002000', kind: 'close', date: '2026-11-19', reason: '缺少收盘价' },
  { code: 'USD/CNY', kind: 'fx', date: '2026-11-18', reason: '缺少报价' },
]
const partial = { ...defaults, last_sync_failures: failures, price_synced_at: '2026-11-21T16:03:47Z' }
const result = {
  price: { success: 3, failed: 1, failures: failures.slice(0, 2) },
  fx: { success: 0, failed: 1 }, as_of: '2026-11-21T16:03:47Z',
}

async function setup(t, responses, run) {
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { delete globalThis.document })
  const calls = []
  t.mock.method(globalThis, 'fetch', (path, { method, headers, body }) => {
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

test('首次进入数据源，显示两个已开启的开关、未同步状态和外币折算提醒', async t => {
  const { html } = await setup(t, [defaults])
  for (const label of ['价格同步', '汇率同步']) {
    assert.ok(html.includes(`aria-label="${label}" aria-checked="true"`))
  }
  assert.equal(html.match(/从未同步/g).length, 2)
  assert.match(html, /外币资产无法折算/)
  assert.doesNotMatch(html, /同步失败清单/)
})

test('切换开关仅提交一个布尔字段，保存期间不重复写入或同步', async t => {
  const fxOnly = { ...defaults, price_sync_enabled: false }
  const off = { ...fxOnly, fx_sync_enabled: false }
  const { html, calls } = await setup(t, [defaults, fxOnly, off], async card => {
    await Promise.all([card.perform('price'), card.perform('sync'), card.perform('price')])
    assert.deepEqual(card.settings.value, fxOnly)
    await card.perform('fx')
  })
  assert.deepEqual(calls, [
    ['GET', '/api/portfolio/settings/', undefined, null],
    ['PATCH', '/api/portfolio/settings/', { price_sync_enabled: false }, 'test'],
    ['PATCH', '/api/portfolio/settings/', { fx_sync_enabled: false }, 'test'],
  ])
  assert.equal(html.match(/aria-checked="false"/g).length, 2)
  assert.match(html, /同步已关闭/)
})

test('立即同步后刷新两类数据源，按资产只数展示结果，按日期逐项列出失败', async t => {
  const { html, calls } = await setup(t, [defaults, result, partial], async card => {
    const pending = card.perform('sync')
    assert.equal(card.busy.value, 'sync')
    await Promise.all([pending, card.perform('fx'), card.perform('sync')])
  })
  assert.deepEqual(calls, [
    ['GET', '/api/portfolio/settings/', undefined, null],
    ['POST', '/api/portfolio/assets/sync/', undefined, 'test'],
    ['GET', '/api/portfolio/settings/', undefined, null],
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
  const repaired = { ...defaults, price_synced_at: result.as_of, fx_synced_at: result.as_of }
  const { html, calls, card } = await setup(t, [partial, success, new Response(null, { status: 503 }), repaired],
    card => card.perform('sync'))
  assert.match(html, /价格成功 1 只.*失败 0 只/)
  assert.match(html, /数据源设置加载失败.*重试/s)
  assert.equal(card.settings.value, null)
  await card.perform('load')
  assert.equal(card.loadError.value, false)
  assert.deepEqual(card.settings.value, repaired)
  assert.deepEqual(card.result.value, success)
  assert.deepEqual(calls.map(row => row[0]), ['GET', 'POST', 'GET', 'GET'])
  const restored = await setup(t, [repaired])
  assert.doesNotMatch(restored.html, /同步失败|外币资产无法折算/)
})

test('保存被拒显示原文，响应中断后核对服务端状态，均不自动重发写操作', async t => {
  const changed = { ...defaults, fx_sync_enabled: false }
  const responses = [
    defaults, Response.json({ detail: '无权修改' }, { status: 403 }), defaults,
    new Error('断开'), changed, new Response(null, { status: 503 }), changed,
  ]
  const { card, calls } = await setup(t, responses)
  await card.perform('price')
  assert.equal(card.actionError.value, '无权修改')
  assert.deepEqual(card.settings.value, defaults)
  await card.perform('fx')
  assert.match(card.actionError.value, /核对开关/)
  assert.deepEqual(card.settings.value, changed)
  await card.perform('sync')
  assert.match(card.actionError.value, /未收到同步结果/)
  assert.equal(card.result.value, null)
  assert.deepEqual(calls.map(row => row[0]), ['GET', 'PATCH', 'GET', 'PATCH', 'GET', 'POST', 'GET'])
})
