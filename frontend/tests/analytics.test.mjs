import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate } from 'node:timers/promises'
import { createSSRApp, effectScope, nextTick, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { fetchPerformance } = await server.ssrLoadModule('/src/api/analytics.ts')
const { gainSeries } = await server.ssrLoadModule('/src/components/analytics/gainSeries.ts')
const { default: GainChart } = await server.ssrLoadModule('/src/components/analytics/GainChart.vue')
const { usePerformance } = await server.ssrLoadModule('/src/composables/usePerformance.ts')
const { session } = await server.ssrLoadModule('/src/auth/session.ts')
const { ledgerRevision } = await server.ssrLoadModule('/src/stores/ledger.ts')

function point(day, value) {
  return {
    date: `2026-11-${day}`, total_gain: value, holding_gain: value, realized_gain: '0.00',
    missing_price: Number(value === null), missing_fx: 0, estimated: false,
  }
}

const report = {
  points: [point(19, '1.00'), point(20, '3.45')],
  months: [{ start: '2026-11-19', end: '2026-11-20', gain: '2.45', unavailable_days: 0, estimated: false }],
}

test('按账号和时间范围读取收益，拒绝无效日期、乱序、非金额和残缺统计', async t => {
  let body = report
  t.mock.method(globalThis, 'fetch', (url, init) => {
    assert.equal(url, '/api/analytics/performance/?range=quarter')
    assert.equal(init.headers.get('X-User-Id'), '9')
    assert.equal(init.cache, 'no-store')
    return Response.json(body)
  })
  assert.deepEqual(await fetchPerformance('quarter', 9), report)
  for (const wrong of [
    { points: [point(31, '0.01')] },
    { points: report.points.toReversed() },
    { points: [point(19, '1.234')] },
    { months: [{ start: '2026-11-20' }] },
    { points: null },
  ]) {
    body = { ...report, ...wrong }
    await assert.rejects(fetchPerformance('quarter', 9), /未收到完整的收益记录/)
  }
})

test('切换区间和账号时丢弃迟到响应，账本变动后重新加载，失败后可以重试', async t => {
  const calls = []
  t.mock.method(globalThis, 'fetch', (url, init) => {
    const call = { ...Promise.withResolvers(), url, ...init }
    calls.push(call)
    return call.promise
  })
  const scope = effectScope()
  t.after(() => {
    scope.stop()
    session.user = null
  })
  session.user = { id: 7 }
  const range = ref('all')
  const view = scope.run(() => usePerformance(range))
  assert.equal(view.loading.value, true)
  range.value = 'month'
  await nextTick()
  assert.equal(calls[0].signal.aborted, true)
  assert.match(calls[1].url, /range=month$/)
  calls[1].resolve(Response.json(report))
  await setImmediate()
  calls[0].resolve(Response.json({ points: [], months: [] }))
  await setImmediate()
  assert.deepEqual(view.report.value, report)
  ledgerRevision.value++
  await nextTick()
  assert.equal(view.report.value, null)
  session.user = { id: 8 }
  await nextTick()
  assert.equal(calls[2].signal.aborted, true)
  calls[2].resolve(Response.json(report))
  await setImmediate()
  assert.equal(view.report.value, null)
  assert.equal(view.loading.value, true)
  assert.equal(calls[3].headers.get('X-User-Id'), '8')
  calls[3].resolve(Response.json({ detail: '读取失败' }, { status: 503 }))
  await setImmediate()
  assert.equal(view.error.value, '读取失败')
  view.retry()
  await nextTick()
  calls[4].resolve(Response.json({ points: [], months: [] }))
  await setImmediate()
  assert.equal(view.error.value, '')
  assert.equal(view.loading.value, false)
  assert.deepEqual(view.report.value, { points: [], months: [] })
  session.user = null
  await nextTick()
  assert.equal(view.report.value, null)
  assert.equal(calls.length, 5)
})

test('走势按自然日留空，缺行情或缺快照不连线，大额变动一分仍可区分', () => {
  const series = gainSeries([
    point(10, '9007199254740991.01'), point(11, '9007199254740991.02'),
    point(12, null), point(13, '9007199254740991.02'), point(15, '9007199254740991.01'),
  ])
  assert.deepEqual(series.lines, ['0,100 20,0'])
  assert.deepEqual(series.singles, [3, 4])
  assert.equal(series.markers[2].y, null)
  assert.equal(series.markers[3].x, 60)
  assert.equal(series.ticks.length, 2)
  assert.match(series.ticks[0].label, /\.02$/)
  assert.match(series.ticks[1].label, /\.01$/)
  assert.equal(gainSeries([point(12, null)]), null)
  assert.equal(gainSeries([point(12, '-0.01'), point(13, '0.01')]).zero, 50)
  const lone = gainSeries([point(12, '-0.00')])
  assert.equal(lone.markers[0].x, 50)
  assert.equal(lone.markers[0].y, 50)
  assert.equal(lone.ticks.length, 1)
})

test('走势图默认显示最新结算日，缺行情显示缺口并保留已实现收益', async () => {
  const render = points => renderToString(createSSRApp(GainChart, { points }))
  const html = await render(report.points)
  assert.match(html, /role="slider".*?aria-valuenow="2".*?2026-11-20 累计收益/)
  assert.match(html, /<polyline/)
  assert.match(html, /aria-label="下一个结算日" disabled/)
  const missing = await render([{ ...point(20, null), realized_gain: '-12.34' }])
  assert.match(missing, /当日缺少价格/)
  assert.match(missing, /12\.34/)
  assert.match(missing, /没有可估值的快照/)
  assert.doesNotMatch(missing, /role="slider"/)
})
