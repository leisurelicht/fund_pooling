import assert from 'node:assert/strict'
import test from 'node:test'
import { createSSRApp, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer({ userId: 1 })
const { default: List } = await server.ssrLoadModule('/src/components/overview/PositionList.vue')
const { openEntryKey } = await server.ssrLoadModule('/src/composables/useRecordEntry.ts')
const { usePositions } = await server.ssrLoadModule('/src/composables/usePositions.ts')
const { useColumnSettings } = await server.ssrLoadModule('/src/composables/useColumnSettings.ts')

const row = {
  asset_code: '510300', asset_name: '沪深300', asset_type: 'etf', currency: 'CNY',
  venue: 'exchange', channel_id: 2, channel_name: '直销', shares: '100.0000',
  cost_per_share: '2.0000', latest_price: '2.1000', remaining_cost: '200.00',
  market_value: '210.00', holding_gain: '10.00', holding_gain_pct: '5.00',
}
const totals = {
  count: 29, market_value: '98765422224690913.28', holding_gain_pct: '3.21',
  holding_gain: '123.45', missing_price: 0, missing_fx: 0,
}

function screen(t, data, path = '/') {
  globalThis.window = { localStorage: { setItem() {} } }
  t.after(() => {
    useColumnSettings().reset()
    delete globalThis.window
  })
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json(data))
  const enter = t.mock.fn()

  async function render(prepare = state => state.refresh()) {
    const media = Object.assign(new EventTarget(), { matches: true })
    window.matchMedia = () => media
    const router = createRouter({ history: createMemoryHistory(), routes: [
      { path: '/', name: 'home', component: List },
      { path: '/assets/:code?', name: 'asset-detail', component: { render: () => null } },
    ] })
    await router.push(path)
    const app = createSSRApp({
      ...List,
      props: {},
      async setup(_props, ctx) {
        const positions = usePositions(ref(null), () => true)
        const state = List.setup({ state: positions }, ctx)
        await prepare({ ...positions, openEntry: state.openEntry }, mobile => {
          media.matches = mobile
          media.dispatchEvent(new Event('change'))
        })
        return state
      },
    })
    const html = await renderToString(app.use(router).provide(openEntryKey, enter))
    return html.replace(/<!--.*?-->/g, '').replace(/<span class="pc__part"[^>]*>([^<]*)<\/span>/g, '$1')
  }
  return { render, fetch, enter }
}

test('移动卡片区分同名场所，仅展示概览字段，合计取所有分页并保留分位', async t => {
  const { render, enter } = screen(t, {
    count: 29, totals,
    results: [row, { ...row, venue: 'otc', market_value: '191.22', holding_gain_pct: '-4.39' }],
  })
  const html = await render(async state => {
    state.openEntry()
    await state.refresh()
  })
  assert.equal(enter.mock.callCount(), 1)
  assert.match(html, /按资产.*按渠道.*显示已清仓.*列设置.*记一笔/)
  assert.doesNotMatch(html, /<table|成本价|100\.0000|2\.1000/)
  assert.equal(html.match(/href="\/assets\/510300"/g)?.length, 2)
  assert.match(html, /沪深300.*场内.*¥210\.00.*pt__gain--up.*\+5\.00% ↑/)
  assert.match(html, /沪深300.*场外.*¥191\.22.*pt__gain--down.*-4\.39% ↓/)
  assert.match(html, /pc__total.*合计 29 只.*¥98,765,422,224,690,913\.28.*\+3\.21% ↑.*1 \/ 2/)
})

test('按渠道显示小计、缺行情说明与清仓标记，特殊代码沿用详情查询路由', async t => {
  const subtotal = { ...totals, count: 2, market_value: '210.00', missing_price: 1, missing_fx: 1 }
  const { render, fetch } = screen(t, {
    count: 3, totals: { ...totals, missing_price: 2, missing_fx: 1 },
    channel_groups: [{ channel_id: 2, channel_name: '直销', subtotal }],
    results: [
      row,
      { ...row, asset_code: 'A/B', latest_price: null, valuation_fx_rate: null, market_value: null, holding_gain_pct: null },
      { ...row, asset_code: 'C', shares: '0.0000', market_value: '0.00', holding_gain_pct: null },
    ],
  }, '/?group=channel&include_zero=1&page=2&ordering=asset_name')
  const html = await render()
  assert.match(fetch.mock.calls[0].arguments[0], /group=channel.*ordering=asset_name.*include_zero=1.*page=2.*page_size=1/)
  assert.match(html, /pc__channel.*直销.*href="\/assets\?code=A\/B".*暂无收盘价.*缺少汇率.*—/)
  assert.match(html, /pc__card--closed.*已清仓.*¥0\.00/)
  assert.match(html, /渠道小计 2 只.*1 行缺价未计入.*1 行缺汇率未计入.*¥210\.00/)
  assert.match(html, /合计 29 只.*2 行缺价未计入.*2 \/ 3/)
})

test('移动与桌面跨断点复用一次请求，表格仍按已选字段排序且无重复工具栏', async t => {
  const { render, fetch } = screen(t, { count: 29, totals, results: [row] }, '/?page=2&ordering=asset_name')
  const html = await render(async (state, resize) => {
    await state.refresh()
    resize(false)
  })
  assert.equal(fetch.mock.callCount(), 1)
  assert.equal(html.match(/class="pt__toolbar"/g)?.length, 1)
  assert.equal(html.match(/<th\b/g)?.length, 9)
  assert.match(html, /<table.*aria-sort="ascending".*资产.*成本价.*价格.*市值.*持仓收益.*2 \/ 2/)
  assert.doesNotMatch(html, /pc__card|记一笔/)
})

test('极小成本对应的超长收益率保留所有数字、方向与百分号', async t => {
  const { render } = screen(t, {
    count: 1, totals,
    results: [{ ...row, holding_gain_pct: '17894162925312825.84' }],
  })
  assert.match(await render(), /\+17894162925312825\.84% ↑/)
})

test('卡片骨架、空状态、零收益及失败重试与列表数据一致', async t => {
  const data = { count: 0, results: [], totals, empty_reason: 'closed_hidden' }
  const { render, fetch } = screen(t, data)
  const skeleton = await render(() => {})
  assert.equal(skeleton.match(/pc__skeleton/g)?.length, 3)
  assert.doesNotMatch(skeleton, /暂无持仓|pc__total/)
  const empty = await render()
  assert.match(empty, /暂无持仓.*勾选「显示已清仓」/)
  assert.doesNotMatch(empty, /pc__card/)
  data.results = [{ ...row, holding_gain_pct: '-0.00' }]
  data.count = 1
  const error = await render(async state => {
    await state.refresh()
    fetch.mock.mockImplementationOnce(async () => new Response(null, { status: 503 }))
    await state.refresh(true)
  })
  assert.match(error, /持仓数据暂时无法加载.*重试.*沪深300.*0\.00%/)
  assert.doesNotMatch(error, /-0\.00%/)
})

test('卡片四项的 16 种显隐配置均同步到渠道小计和合计，全部关闭时显示引导', async t => {
  const { render } = screen(t, {
    count: 2, totals, results: [row],
    channel_groups: [{ channel_id: 2, channel_name: '直销', subtotal: totals }],
  }, '/?group=channel')
  const { isVisible, toggle } = useColumnSettings(ref(true))
  const fields = ['asset_name', 'venue', 'market_value', 'holding_gain_pct']
  for (let mask = 0; mask < 16; mask++) {
    fields.forEach((field, index) => {
      if (isVisible(field) !== !!(mask & (1 << index))) toggle(field)
    })
    const html = await render()
    assert.equal(html.includes('请选择要显示的列'), !mask)
    assert.equal(html.includes('href="/assets/510300"'), !!mask)
    assert.equal(html.includes('class="pc__name"'), !!(mask & 1))
    assert.equal(html.includes('pc__capsule--exchange'), !!(mask & 2))
    assert.equal(html.match(/class="pc__value"/g)?.length ?? 0, (mask & 4) ? 3 : 0)
    assert.equal(html.match(/\bpc__pct\b/g)?.length ?? 0, (mask & 8) ? 3 : 0)
    if (mask && !(mask & 1)) assert.match(html, /aria-label="查看沪深300详情"/)
  }
})

test('关闭收益率后仍保留市值的缺价说明，不展示隐藏列的零成本提示', async t => {
  const { render } = screen(t, {
    count: 2, totals, results: [
      { ...row, holding_gain_pct: null, remaining_cost: '0.00' },
      { ...row, asset_code: '000001', latest_price: null, market_value: null, holding_gain_pct: null },
    ],
  })
  const { toggle } = useColumnSettings(ref(true))
  toggle('holding_gain_pct')
  const html = await render()
  assert.match(html, /暂无收盘价，点击填写/)
  assert.doesNotMatch(html, /剩余持仓成本为零|pc__pct|持仓收益率/)
})
