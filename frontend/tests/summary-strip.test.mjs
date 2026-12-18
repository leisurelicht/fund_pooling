import assert from 'node:assert/strict'
import test from 'node:test'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { routerKey } from 'vue-router'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer({ userId: 1 })
const { default: Strip } = await server.ssrLoadModule('/src/components/overview/SummaryStrip.vue')

const summary = {
  total_market_value: '98765422224690913.28',
  daily_gain: '-35.20', daily_gain_pct: '-4.0150', daily_gain_reason: null,
  total_gain: '98000000000000000.15', total_gain_pct: '35.27',
  cost_basis: '765432109876543.21', in_transit: '200.15', holding_days: 100,
  price_as_of: '2026-12-11', fx_as_of: '2026-12-09', fx_missing: 0,
}

function screen(t, data = summary) {
  const media = Object.assign(new EventTarget(), { matches: true })
  globalThis.window = { matchMedia: () => media }
  t.after(() => { delete globalThis.window })
  t.mock.method(globalThis, 'fetch', async () => Response.json(data))

  return async (prepare = async state => state.refresh()) => {
    const app = createSSRApp({
      ...Strip,
      async setup(props, ctx) {
        const state = Strip.setup(props, ctx)
        await prepare(state, mobile => {
          media.matches = mobile
          media.dispatchEvent(new Event('change'))
        })
        return state
      },
    })
    app.provide(routerKey, {})
    return renderToString(app)
  }
}

test('窄屏首行总资产和第二行涨跌、收益始终可见，更多按钮控制其余三项', async t => {
  const render = screen(t)
  const html = await render()
  const [main, extras] = html.split('class="strip__extras"')
  assert.match(main, /总资产.*今日涨跌.*累计收益/)
  assert.doesNotMatch(main, /剩余持仓成本|在途资金|持仓天数/)
  const id = main.match(/class="strip__more"[^>]*aria-expanded="false"[^>]*aria-controls="([^"]+)"/)?.[1]
  assert.ok(id && main.includes('id="' + id + '"'))
  assert.match(main, /更多.*▼/)
  assert.match(extras, /aria-hidden="true".*剩余持仓成本.*在途资金.*持仓天数/)
  assert.match(extras, /价格更新至 12-11.*汇率更新至 12-09/)
  const expanded = await render(async state => {
    state.showMore.value = true
    await state.refresh()
    await state.refresh(true)
  })
  assert.match(expanded, /strip__more"[^>]*aria-expanded="true".*收起.*▲/)
  assert.match(expanded, /strip__extras"[^>]*aria-hidden="false".*200\.15.*100 天/)
})

test('从详情返回时，迟到的累计收益率说明随指标同步占位', async t => {
  const render = screen(t)
  const pending = await render(state => { state.showReturnBasis.value = true })
  assert.match(pending, /<p\b[^>]*\bhidden\b[^>]*class="strip__basis"/)
  const restored = await render(async state => {
    state.showMore.value = true
    state.showReturnBasis.value = true
    await state.refresh()
  })
  assert.match(restored, /strip__more"[^>]*aria-expanded="true"/)
  assert.match(restored, /strip__rate-toggle"[^>]*aria-expanded="true"/)
  assert.match(restored, /<p\b[^>]*class="strip__basis"[^>]*>\s*累计收益包含/)
  assert.doesNotMatch(restored, /<p\b[^>]*\bhidden\b/)
})

test('指标跨断点切回桌面显示全部六项，金额不丢分，百分比按十进制显示两位', async t => {
  const render = screen(t)
  const mobile = await render()
  const desktop = await render(async (state, resize) => {
    await state.refresh()
    resize(false)
  })
  assert.doesNotMatch(desktop, /strip__more/)
  assert.match(desktop, /strip__extras"[^>]*aria-hidden="false"/)
  assert.match(desktop, /价格更新至 12月11日.*汇率更新至 12月9日/)
  for (const rendered of [mobile, desktop]) {
    // 合并大额数字的千分位换行分组，核对完整显示值。
    const html = rendered.replace(/<!--.*?-->/g, '').replace(/<span class="strip__part"[^>]*>([^<]*)<\/span>/g, '$1')
    assert.match(html, /98,765,422,224,690,913\.28/)
    assert.match(html, /765,432,109,876,543\.21/)
    assert.match(html, /strip__gain--up\b[^>]*>\+¥98,000,000,000,000,000\.15/)
    assert.match(html, /strip__gain--down\b[^>]*>-4\.02%/)
    assert.match(html, /strip__rate-toggle.*\+35\.27%/)
    assert.equal(html.match(/class="strip__label"/g)?.length, 6)
  }
})

test('移动和桌面均将舍入到零的涨跌率显示为中性值，实际盈亏一分仍保留方向', async t => {
  const data = { ...summary }
  const render = screen(t, data)
  for (const mobile of [true, false]) {
    for (const negative of [true, false]) {
      const sign = negative ? '-' : ''
      data.daily_gain = data.total_gain = sign + '0.01'
      data.daily_gain_pct = sign + '0.0001'
      data.total_gain_pct = sign + '0.00'
      const html = await render(async (state, resize) => {
        resize(mobile)
        await state.refresh()
      })
      assert.equal(html.match(/class="strip__pct"[^>]*>0\.00%/g)?.length, 2)
      assert.equal(html.match(negative ? /-¥0\.01/g : /\+¥0\.01/g)?.length, 2)
      assert.equal(html.match(negative ? /strip__gain--down/g : /strip__gain--up/g)?.length, 2)
    }
  }
})

test('已舍入的负零金额保持中性，百分比半分边界按十进制保留方向', async t => {
  const render = screen(t, {
    ...summary, daily_gain: '-0.00', total_gain: '0.00',
    daily_gain_pct: '-0.0050', total_gain_pct: '0.0050',
  })
  const html = await render()
  assert.doesNotMatch(html, /[-+]¥0\.00|strip__gain--\w+ strip__value/)
  assert.match(html, /strip__gain--down\b[^>]*>-0\.01%/)
  assert.match(html, /strip__gain--up\b[^>]*>\+0\.01%/)
})

test('窄屏骨架、缺汇率与刷新失败仍保留正确分组和提示入口', async t => {
  const render = screen(t, {
    ...summary, daily_gain: null, daily_gain_pct: null, daily_gain_reason: '缺少估值汇率',
    fx_missing: 2, fx_as_of: null, holding_days: 0,
  })
  const loading = await render(() => {})
  assert.equal(loading.match(/strip__label--skeleton/g)?.length, 6)
  assert.match(loading, /strip__extras"[^>]*aria-hidden="true"/)
  const html = await render(async state => {
    await state.refresh()
    globalThis.fetch.mock.mockImplementationOnce(async () => new Response(null, { status: 503 }))
    await state.refresh(true)
  })
  assert.doesNotMatch(html, /汇率更新至|undefined 天/)
  assert.match(html, /strip__hint[^>]*>缺少估值汇率/)
  assert.match(html, /0 天/)
  assert.match(html, /2 个外币持仓缺少汇率数据.*前往设置/)
  assert.match(html, /仍显示上次数据.*重试/)
})
