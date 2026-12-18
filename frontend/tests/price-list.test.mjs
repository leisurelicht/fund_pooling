import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate } from 'node:timers/promises'
import { effectScope, h, nextTick, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer({ userId: 1 })
const { priceListInterval, useAssetPriceList, useAssetPrices } = await server.ssrLoadModule('/src/composables/useAssetPrices.ts')
const { useAssetDetail } = await server.ssrLoadModule('/src/composables/useAssetDetail.ts')
const { snapshotRevision } = await server.ssrLoadModule('/src/composables/useSnapshotRebuild.ts')
const { session } = await server.ssrLoadModule('/src/auth/session.ts')
const { default: PriceList } = await server.ssrLoadModule('/src/components/asset-detail/PriceList.vue')

const nav = { date: '2024-02-28', price: '2.1000', source: 'auto', kind: 'nav' }
const iopv = { date: '2024-02-29', price: '2.3050', source: 'manual', kind: 'iopv' }
const close = { ...nav, price: '2.2000', kind: 'close' }
const asset = {
  code: 'ABC', name: '基金', currency: 'CNY', is_listed: true,
  prices: { nav: [nav], close: [close], iopv: [iopv] },
}

function setup(t, fetch) {
  const scope = effectScope()
  t.mock.method(globalThis, 'fetch', (url, options) => fetch(new URL(url, 'http://localhost'), options))
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => {
    scope.stop()
    session.user = null
    delete globalThis.document
  })
  return scope
}

test('合并三类价格并按日期倒序，自动报价无删除入口，场外只能填写净值', async () => {
  const html = await renderToString(h(PriceList, { asset }))
  assert.match(html, /自动重算受影响的历史快照和收益，交易记录保持不变/)
  assert.match(html, /填写价格/)
  assert.match(html, /2024-02-29.*IOPV.*2\.3050.*手工.*2024-02-28.*收盘价.*2\.2000.*自动.*净值.*2\.1000.*自动/s)
  assert.deepEqual(html.match(/aria-label="删除[^"]*"/g), ['aria-label="删除 2024-02-29 IOPV"'])
  assert.match(html, /<option value="close".*<option value="iopv"/s)
  const empty = await renderToString(h(PriceList, {
    asset: { ...asset, is_listed: false, prices: { nav: [], close: [], iopv: [] } },
  }))
  assert.match(empty, /暂无价格记录/)
  assert.match(empty, /<select[^>]*disabled.*<option value="nav"/s)
  assert.doesNotMatch(empty, /收盘价|IOPV|删除/)
  assert.match(empty, /type="date"[^>]*min="0001-01-01"[^>]*max="\d{4}-\d\d-\d\d"[^>]*required/)
})

test('价格校验拒绝零、负数、超限、科学计数法，保存时以字符串补齐四位小数', async t => {
  const writes = []
  setup(t, async (_, { body }) => {
    writes.push(JSON.parse(body))
    return Response.json(iopv)
  })
  let form
  await renderToString(h({
    ...PriceList,
    setup(props, ctx) {
      form = PriceList.setup(props, ctx)
      return form
    },
  }, { asset }))
  form.date.value = iopv.date
  form.kind.value = iopv.kind
  for (const value of ['0', '0.0000', '-1', '100000000', '0.00001', '1e3', ' ']) {
    form.price.value = value
    await form.save()
    assert.match(form.formError.value, /大于零/)
  }
  assert.deepEqual(writes, [])
  form.price.value = ' 2.305 '
  await Promise.all([form.save(), form.save()])
  assert.deepEqual(writes, [{ date: iopv.date, kind: 'iopv', price: '2.3050' }])
  assert.match(form.notice.value, /已保存/)
})

test('历史窗口含首尾 30 日，闰日、年初边界正确，迟到的响应不覆盖，失败可重试', async t => {
  assert.deepEqual(priceListInterval('2024-02-29'), { from: '2024-01-31', to: '2024-02-29' })
  assert.deepEqual(priceListInterval('0001-01-01'), { from: '0001-01-01', to: '0001-01-01' })
  const pending = []
  const scope = setup(t, (url) => new Promise(resolve => pending.push({ url, resolve })))
  const list = scope.run(() => useAssetPriceList(() => asset))
  assert.deepEqual(list.rows.value, [iopv, close, nav])
  assert.equal(pending.length, 0)
  list.through.value = '2024-02-28'
  await nextTick()
  list.through.value = '2024-02-29'
  await nextTick()
  assert.equal(pending[1].url.searchParams.get('from'), '2024-01-31')
  pending[1].resolve(new Response(null, { status: 503 }))
  await setImmediate()
  assert.match(list.error.value, /重试/)
  list.retry()
  await nextTick()
  assert.equal(pending[2].url.href, pending[1].url.href)
  pending[2].resolve(Response.json([iopv]))
  await setImmediate()
  pending[0].resolve(Response.json([nav]))
  await setImmediate()
  assert.equal(list.loading.value, false)
  assert.equal(list.error.value, '')
  assert.deepEqual(list.rows.value, [iopv])
})

test('历史补价、同日覆盖、删除后刷新列表、详情与选中区间曲线', async t => {
  const charts = []
  let detailReads = 0
  let saved
  const scope = setup(t, async (url, { method, body }) => {
    if (method === 'POST') {
      saved = { ...JSON.parse(body), source: 'manual' }
      return Response.json(saved)
    }
    if (method === 'DELETE') {
      saved = null
      return new Response(null, { status: 204 })
    }
    if (url.pathname.endsWith('/price-list/')) {
      assert.equal(url.searchParams.get('to'), iopv.date)
      return Response.json(saved ? [saved] : [])
    }
    if (url.pathname.endsWith('/prices/')) {
      charts.push(url.href)
      return Response.json(saved ? [saved] : [])
    }
    detailReads++
    return Response.json({ ...asset, holdings: [{ market_value: saved?.price ?? null }] })
  })
  session.user = { id: 1 }
  const detail = scope.run(() => useAssetDetail(asset.code))
  await setImmediate()
  const chart = scope.run(() => useAssetPrices(asset.code, 'close', 'all'))
  const list = scope.run(() => useAssetPriceList(() => detail.asset.value))
  const input = { kind: 'close', date: iopv.date, price: '2.3100' }
  await list.createPrice(input)
  assert.ok(detail.asset.value)
  await setImmediate()
  assert.equal(list.through.value, iopv.date)
  assert.deepEqual(list.rows.value, [{ ...input, source: 'manual' }])
  assert.deepEqual(chart.points.value, list.rows.value)
  assert.equal(detail.holdings.value[0].market_value, '2.3100')

  await list.createPrice({ ...input, price: '2.3200' })
  await setImmediate()
  assert.deepEqual(list.rows.value, [{ ...input, price: '2.3200', source: 'manual' }])
  assert.equal(detail.holdings.value[0].market_value, '2.3200')
  await list.deletePrice(list.rows.value[0])
  await setImmediate()
  assert.deepEqual(list.rows.value, [])
  assert.deepEqual(chart.points.value, [])
  assert.equal(detail.holdings.value[0].market_value, null)
  assert.equal(detailReads, 4)
  assert.equal(charts.length, 4)
  saved = { ...input, source: 'auto' }
  snapshotRevision.value++
  await setImmediate()
  assert.equal(list.through.value, iopv.date)
  assert.deepEqual(list.rows.value, [saved])
  assert.deepEqual(chart.points.value, [saved])
  assert.equal(detail.holdings.value[0].market_value, input.price)
  assert.equal(detailReads, 5)
  assert.equal(charts.length, 5)
  assert.equal(new Set(charts).size, 1)
  assert.match(charts[0], /kind=close&from=0001-01-01/)
})

test('删除遇自动报价冲突保留后端错误并重读价格；旧资产的写回执不影响新资产', async t => {
  let reads = 0
  let finish
  const scope = setup(t, (_, { method }) => {
    if (method === 'DELETE') return Response.json({ detail: '自动同步的价格不可删除' }, { status: 409 })
    if (method === 'POST') return new Promise(resolve => { finish = resolve })
    reads++
    return Response.json([{ ...iopv, source: 'auto' }])
  })
  const active = ref(asset)
  const list = scope.run(() => useAssetPriceList(() => active.value))
  await assert.rejects(list.deletePrice(iopv), /自动同步的价格不可删除/)
  await setImmediate()
  assert.equal(list.rows.value[0].source, 'auto')
  assert.equal(reads, 1)
  const pending = list.createPrice(iopv)
  await setImmediate()
  const original = list.through.value
  active.value = { ...asset, code: 'DEF' }
  await setImmediate()
  assert.equal(reads, 2)
  finish(Response.json(iopv))
  await pending
  await setImmediate()
  assert.equal(reads, 2)
  assert.equal(list.through.value, original)
})
