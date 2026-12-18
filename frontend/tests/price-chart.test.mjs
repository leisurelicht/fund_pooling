import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate } from 'node:timers/promises'
import { effectScope, h, nextTick, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { priceSeries } from '../src/components/asset-detail/priceSeries.ts'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer({ userId: 1 })
const { priceInterval, useAssetPrices } = await server.ssrLoadModule('/src/composables/useAssetPrices.ts')
const { default: PriceChart } = await server.ssrLoadModule('/src/components/asset-detail/PriceChart.vue')
const first = { date: '2024-02-28', price: '99999999.9999', source: 'manual' }
const last = { date: '2024-03-03', price: '99999999.9998', source: 'auto' }

test('时间范围按上海自然日回推，月末和闰年不滚入下个月', () => {
  assert.deepEqual(priceInterval(1, '2024-03-31'), { from: '2024-02-29', to: '2024-03-31' })
  assert.equal(priceInterval(1, '2026-01-15').from, '2025-12-15')
  assert.equal(priceInterval(3, '2026-05-31').from, '2026-02-28')
  assert.equal(priceInterval(12, '2024-02-29').from, '2023-02-28')
  assert.equal(priceInterval('all', '2024-02-29').from, '0001-01-01')
})

test('价格曲线横坐标保留实际天数间隔，纵轴区分万分位，单点和横盘居中', () => {
  assert.equal(priceSeries([]), null)
  assert.equal(priceSeries([first]).line, '50,50')
  assert.equal(priceSeries([first, { ...last, price: first.price }]).line, '0,50 100,50')
  const chart = priceSeries([first, { ...last, date: '2024-02-29' }, last])
  assert.equal(chart.line, '0,0 25,100 100,100')
  assert.deepEqual(chart.ticks, [{ y: 0, label: first.price }, { y: 100, label: last.price }])
})

test('切换类型、区间和代码清空旧点，迟到响应无法覆盖新结果，失败可重试', async t => {
  const pending = []
  t.mock.method(globalThis, 'fetch', url => new Promise(resolve => {
    pending.push({ url: new URL(url, 'http://localhost'), resolve })
  }))
  const code = ref('ABC')
  const range = ref(1)
  const kind = ref('nav')
  const scope = effectScope()
  t.after(() => scope.stop())
  const state = scope.run(() => useAssetPrices(code, kind, range))
  assert.ok(state.loading.value)
  assert.equal(pending[0].url.searchParams.get('kind'), 'nav')
  kind.value = 'close'
  await nextTick()
  assert.equal(pending[1].url.searchParams.get('kind'), 'close')
  range.value = 'all'
  await nextTick()
  assert.equal(pending[2].url.searchParams.get('from'), '0001-01-01')
  pending[1].resolve(new Response(null, { status: 503 }))
  await setImmediate()
  assert.ok(state.loading.value)
  assert.equal(state.error.value, '')
  pending[2].resolve(Response.json([last]))
  await setImmediate()
  pending[0].resolve(Response.json([first]))
  await setImmediate()
  assert.equal(state.loading.value, false)
  assert.deepEqual(state.points.value, [last])

  code.value = 'DEF'
  await nextTick()
  assert.match(pending[3].url.pathname, /DEF\/prices\/$/)
  assert.deepEqual(state.points.value, [])
  pending[3].resolve(new Response(null, { status: 500 }))
  await setImmediate()
  assert.match(state.error.value, /重试/)
  state.retry()
  await nextTick()
  assert.equal(pending[4].url.href, pending[3].url.href)
  pending[4].resolve(Response.json([]))
  await setImmediate()
  assert.equal(state.loading.value, false)
  assert.equal(state.error.value, '')
  assert.deepEqual(state.points.value, [])
})

test('场外只画净值，上市展示折溢价与类型切换，空数据不绘制折线', async t => {
  t.mock.method(globalThis, 'fetch', async () => Response.json([]))
  async function render(is_listed, points) {
    const prices = { close: [{ price: '2.3500' }], nav: [{ price: '2.3450' }] }
    const asset = { code: 'ABC', is_listed, prices, currency: 'USD' }
    return renderToString(h({
      ...PriceChart,
      setup(props, ctx) {
        const state = PriceChart.setup(props, ctx)
        state.points.value = points
        state.loading.value = false
        return state
      },
    }, { asset }))
  }
  const otc = await render(false, [last])
  assert.doesNotMatch(otc, /折溢价|收盘价|价格类型|polyline/)
  assert.match(otc, /<circle/)
  assert.match(otc, /99999999\.9998 USD/)
  const listed = await render(true, [first, last])
  assert.match(listed, /当前折溢价.*\+0\.21%/)
  assert.match(listed, /aria-pressed="true"[^>]*>近1月/)
  assert.match(listed, /aria-pressed="true"[^>]*>净值/)
  assert.match(listed, /aria-pressed="false"[^>]*>收盘价/)
  assert.match(listed, /<polyline[^>]*points="0,0 100,100"/)
  const empty = await render(false, [])
  assert.match(empty, /暂无价格数据/)
  assert.doesNotMatch(empty, /<svg/)
})
