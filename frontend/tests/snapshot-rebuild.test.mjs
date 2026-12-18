import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate } from 'node:timers/promises'
import { createSSRApp, effectScope, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { default: Notice } = await server.ssrLoadModule('/src/components/app/SnapshotRebuildNotice.vue')
const { useSnapshotRebuild, snapshotRevision, snapshotsRecalculated, trackQuoteWrite } =
  await server.ssrLoadModule('/src/composables/useSnapshotRebuild.ts')
const { useAssetPriceList } = await server.ssrLoadModule('/src/composables/useAssetPrices.ts')
const { usePerformance } = await server.ssrLoadModule('/src/composables/usePerformance.ts')
const { session } = await server.ssrLoadModule('/src/auth/session.ts')
const { ledgerReceipt, publishLedgerReceipt } = await server.ssrLoadModule('/src/stores/ledger.ts')
const range = { from_date: '2026-11-17', to_date: '2026-11-20' }
const idle = { status: 'idle', ranges: [], error: '', settled_count: 0 }
const pending = { status: 'pending', ranges: [range], error: '' }
const syncing = { ...pending, status: 'syncing' }
const failed = { ...pending, status: 'failed', error: '该日结算数据超出可计算或存储范围' }

function monitor(t, fetch) {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  globalThis.document = { hidden: false }
  const scope = effectScope()
  session.user = { id: 7 }
  t.mock.method(globalThis, 'fetch', fetch)
  t.after(() => {
    scope.stop()
    session.user = null
    delete globalThis.document
  })
  return { scope, ...scope.run(useSnapshotRebuild) }
}

test('自动重算完成后更新收益分析，关闭交易回执不会取消查询或重算', async t => {
  let response = pending
  let reports = 0
  let reads = 0
  const view = monitor(t, async (url, init) => {
    assert.equal(init.headers.get('X-User-Id'), '7')
    if (url.startsWith('/api/analytics/')) {
      reports++
      return Response.json({ points: [], months: [] })
    }
    assert.equal(url, '/api/snapshots/rebuild-status/')
    assert.equal(init.method, 'GET')
    reads++
    return Response.json(response)
  })
  view.scope.run(() => usePerformance(ref('all')))
  publishLedgerReceipt(session.user, { id: 1, recalculate_ranges: [range] })
  await setImmediate()
  assert.deepEqual(view.state.value, pending)
  const oldReports = reports
  ledgerReceipt.value = null
  response = syncing
  t.mock.timers.tick(2000)
  await setImmediate()
  assert.deepEqual(view.state.value, syncing)
  assert.equal(reports, oldReports)
  response = idle
  t.mock.timers.tick(2000)
  await setImmediate()
  assert.equal(view.state.value.status, 'idle')
  assert.equal(reports, oldReports + 1)
  assert.equal(reads, 3)
  view.scope.stop()
  t.mock.timers.tick(61000)
  assert.equal(reads, 3)
})

test('仅补齐历史行情时快照天数不变，仍会刷新收益且不会重复请求', async t => {
  let stamp = '2026-12-01T12:00:00Z'
  const view = monitor(t, async () => Response.json({
    ...idle, settled_count: 10, history_updated_at: stamp,
  }))
  await view.check()
  const initial = snapshotRevision.value
  stamp = '2026-12-01T12:02:00Z'
  t.mock.timers.tick(60000)
  await setImmediate()
  assert.equal(snapshotRevision.value, initial + 1)
  t.mock.timers.tick(60000)
  await setImmediate()
  assert.equal(snapshotRevision.value, initial + 1)
})

test('手动重算后等后台行情到达再刷新一次', async t => {
  let response = syncing
  const view = monitor(t, async () => Response.json(response))
  const initial = snapshotRevision.value
  snapshotsRecalculated()
  await setImmediate()
  assert.equal(view.state.value.status, 'syncing')
  assert.equal(snapshotRevision.value, initial)
  response = idle
  t.mock.timers.tick(2000)
  await setImmediate()
  assert.equal(snapshotRevision.value, initial + 1)
})

test('修改和删除价格主动查看进度，跨过轮询周期的快速重算也会更新已打开的收益页面', async t => {
  let status = idle
  let reads = 0
  let reports = 0
  const view = monitor(t, async (url, { method, headers }) => {
    if (url === '/api/snapshots/rebuild-status/') {
      assert.equal(headers.get('X-User-Id'), '7')
      reads++
      return Response.json(status)
    }
    if (url.startsWith('/api/analytics/')) {
      reports++
      return Response.json({ points: [], months: [] })
    }
    if (method === 'DELETE') return new Response(null, { status: 204 })
    return Response.json([])
  })
  document.cookie = 'csrftoken=test'
  view.scope.run(() => usePerformance(ref('all')))
  const prices = view.scope.run(() => useAssetPriceList(() => ({ code: 'ABC', prices: {} })))
  const row = { date: '2026-11-17', price: '1.25', kind: 'nav' }
  await view.check()
  status = pending
  await prices.createPrice(row)
  await setImmediate()
  assert.equal(reads, 2)
  assert.equal(reports, 1)
  assert.equal(view.state.value.status, 'pending')
  status = { ...idle, settled_count: 8, history_updated_at: '2026-11-18T13:45:00Z' }
  t.mock.timers.tick(2000)
  await setImmediate()
  assert.equal(reports, 2)
  status = { ...status, history_updated_at: '2026-11-18T13:46:00Z' }
  await prices.deletePrice(row)
  await setImmediate()
  assert.equal(reports, 3)
  await prices.createPrice(row)
  await setImmediate()
  assert.equal(reads, 5)
  assert.equal(reports, 3)
  await prices.createPrice({ ...row, kind: 'iopv' })
  await setImmediate()
  assert.equal(reads, 5)
})

test('修价响应丢失也检查后台状态，切换账号后不查询上一笔操作', async t => {
  let status = failed
  let reads = 0
  const view = monitor(t, async () => {
    reads++
    return Response.json(status)
  })
  await view.check()
  const initial = snapshotRevision.value
  status = idle
  await assert.rejects(trackQuoteWrite(Promise.reject(new Error('中断'))), /中断/)
  await setImmediate()
  assert.equal(snapshotRevision.value, initial + 1)
  assert.equal(reads, 2)
  const delayed = Promise.withResolvers()
  const pendingWrite = trackQuoteWrite(delayed.promise)
  session.user = { id: 8 }
  delayed.resolve(123)
  assert.equal(await pendingWrite, 123)
  await setImmediate()
  assert.equal(reads, 2)
  assert.equal(view.state.value, null)
})

test('后台在两次空闲查询间补齐了历史，已打开的收益分析自动刷新一次', async t => {
  let count = 0
  let reports = 0
  const view = monitor(t, async url => {
    if (url.startsWith('/api/analytics/')) {
      reports++
      return Response.json({ points: [], months: [] })
    }
    return Response.json({ ...idle, settled_count: count })
  })
  view.scope.run(() => usePerformance(ref('all')))
  await view.check()
  assert.equal(reports, 1)
  count = 6
  t.mock.timers.tick(60000)
  await setImmediate()
  assert.equal(reports, 2)
  t.mock.timers.tick(60000)
  await setImmediate()
  assert.equal(reports, 2)
  count = 7
  snapshotsRecalculated()
  await setImmediate()
  assert.equal(reports, 3)
})

test('快速完成、网络中断和手动修复均可重新获取最新进度', async t => {
  let response = idle
  const view = monitor(t, async () => response ? Response.json(response) : new Response(null, { status: 503 }))
  const initial = snapshotRevision.value
  publishLedgerReceipt(session.user, { id: 2, recalculate_ranges: [range] })
  await setImmediate()
  assert.equal(snapshotRevision.value, initial + 1)
  response = null
  await view.check()
  assert.equal(view.unavailable.value, true)
  response = failed
  t.mock.timers.tick(10000)
  await setImmediate()
  assert.equal(view.unavailable.value, false)
  assert.deepEqual(view.state.value, failed)
  response = idle
  snapshotsRecalculated()
  await setImmediate()
  assert.deepEqual(view.state.value, idle)
  assert.equal(snapshotRevision.value, initial + 2)
})

test('隐藏页面暂停轮询，切换账号后丢弃旧请求迟到的失败提示', async t => {
  const late = Promise.withResolvers()
  const requests = []
  const view = monitor(t, async (_, init) => {
    requests.push(init)
    if (requests.length === 1) return late.promise
    return Response.json(idle)
  })
  const read = view.check()
  session.user = { id: 8 }
  assert.equal(requests[0].signal.aborted, true)
  late.resolve(Response.json(failed))
  await read
  assert.equal(view.state.value, null)
  document.hidden = true
  await view.check()
  assert.equal(requests.length, 1)
  document.hidden = false
  await view.check()
  assert.equal(requests[1].headers.get('X-User-Id'), '8')
  assert.deepEqual(view.state.value, idle)
})

test('重算期间显示进度，失败和延迟时才展示带起止日期的手动入口', async () => {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/settings', name: 'settings', component: {} }],
  })
  async function render(status) {
    const app = createSSRApp({
      ...Notice,
      setup(props, ctx) {
        const view = Notice.setup(props, ctx)
        view.state.value = status
        return view
      },
    })
    return renderToString(app.use(router))
  }
  assert.doesNotMatch(await render(idle), /重算/)
  assert.match(await render(pending), /正在后台补齐并重算历史快照.*2026-11-17 至 2026-11-20，还有 4 天待处理/s)
  assert.doesNotMatch(await render(pending), /手动重算/)
  const quotes = await render(syncing)
  assert.match(quotes, /正在后台补齐历史行情.*2026-11-17 至 2026-11-20.*自动更新持仓和收益/s)
  assert.doesNotMatch(quotes, /手动重算|还有 4 天待处理|role="alert"/)
  const error = await render(failed)
  assert.match(error, /role="alert"/)
  assert.match(error, /该日结算数据超出/)
  assert.match(error, /href="\/settings\?from_date=2026-11-17&amp;to_date=2026-11-20"/)
  assert.match(await render({ ...pending, status: 'delayed' }), /补算耗时较长.*手动重算/s)
  const single = await render({ ...pending, ranges: [{ ...range, to_date: range.from_date }] })
  assert.match(single, /2026-11-17，还有 1 天待处理/)
  assert.doesNotMatch(single, /2026-11-17 至/)
  const sparse = await render({ ...failed, ranges: [
    { from_date: '2026-11-17', to_date: '2026-11-17' },
    { from_date: '2026-11-20', to_date: '2026-11-20' },
  ] })
  assert.match(sparse, /2026-11-17 至 2026-11-20，还有 2 天待处理/)
  assert.match(sparse, /from_date=2026-11-17&amp;to_date=2026-11-17.*手动重算首段/s)
  const long = await render({ ...failed, ranges: [
    { from_date: '2024-01-01', to_date: '2024-12-30' },
    { from_date: '2024-12-31', to_date: '2025-01-01' },
  ] })
  assert.match(long, /2024-01-01 至 2025-01-01，还有 367 天待处理/)
  assert.match(long, /href="\/settings\?from_date=2024-01-01&amp;to_date=2024-12-30".*手动重算首段/s)
})
