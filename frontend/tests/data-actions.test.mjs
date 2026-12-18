import assert from 'node:assert/strict'
import test from 'node:test'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { routerKey } from 'vue-router'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { default: Actions } = await server.ssrLoadModule('/src/components/data-management/DataActions.vue')
const { session } = await server.ssrLoadModule('/src/auth/session.ts')
const ledger = await server.ssrLoadModule('/src/stores/ledger.ts')
const { lastChannel, rememberChannel } = await server.ssrLoadModule('/src/stores/sips.ts')
const stats = {
  user_id: 7, transactions: 128, sip_plans: 3, sip_create_requests: 5, channels: 4, snapshots: 46, sync_states: 1,
  redemption_receipts: 2, redemption_cancellations: 1, transaction_status_changes: 3, sip_reconciliations: 0,
  sip_slot_occupancies: 1, sip_schedule_windows: 2, sip_missing_rates: 0,
  snapshot_price_dependencies: 2, snapshot_fx_dependencies: 1, snapshot_quote_uses: 3, snapshot_rebuilds: 1,
}

async function render(t, respond, run, props = {}) {
  session.user = { id: 7 }
  const routes = []
  const calls = []
  const downloads = []
  globalThis.document = {
    cookie: 'csrftoken=test',
    createElement(tag) {
      assert.equal(tag, 'a')
      return { click() { downloads.push(this.download) } }
    },
  }
  t.after(() => {
    session.user = null
    delete globalThis.document
  })
  t.mock.method(globalThis, 'fetch', (url, init) => {
    calls.push({ url, ...init })
    return respond(init.method, calls.length)
  })
  const app = createSSRApp({
    ...Actions,
    async setup(props, ctx) {
      const state = Actions.setup(props, ctx)
      await run(state)
      return state
    },
  }, props)
  app.provide(routerKey, { replace: async to => { routes.push(to) } })
  return { html: await renderToString(app), routes, calls, downloads }
}

test('CSV 原样下载 UTF-8 BOM 与原始精度，上海日期命名，连按只下载一次', async t => {
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse('2026-11-19T16:00:01Z') })
  const csv = '\uFEFFasset_name,amount,fx_rate\r\n示例,12.0000,"[{""fx_rate"":""7.123456""},{""fx_rate"":""7.120000""}]"\r\n'
  const create = t.mock.method(URL, 'createObjectURL', () => 'blob:test')
  const { calls, downloads, html } = await render(t, () => new Response(csv, {
    headers: { 'Content-Type': 'text/csv; charset=utf-8', 'X-User-Id': '7' },
  }), actions => Promise.all([actions.download(), actions.download()]))
  assert.deepEqual(downloads, ['transactions_2026-11-20.csv'])
  assert.match(html, /分次赎回的已确认净款按原币合计。成交汇率不同时，fx_rate 列按回单列出明细/)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url, '/api/transactions/export/')
  assert.equal(calls[0].headers.get('X-User-Id'), '7')
  assert.equal(calls[0].method, 'GET')
  assert.match(calls[0].headers.get('Accept'), /text\/csv/)
  const blob = create.mock.calls[0].arguments[0]
  assert.deepEqual(Buffer.from(await blob.arrayBuffer()), Buffer.from(csv))
})

test('拒绝下载错误响应、不同账本文件以及切换账号后迟到的导出', async t => {
  const csv = user => new Response('data', { headers: { 'Content-Type': 'text/csv', 'X-User-Id': user } })
  const { downloads } = await render(t, (_, number) => {
    if (number === 1) return Response.json({ detail: '无法导出' }, { status: 403 })
    if (number === 2) return Response.json({}, { headers: { 'X-User-Id': '7' } })
    return csv(number === 3 ? '8' : '7')
  }, async actions => {
    for (const error of [/无法导出/, /CSV/, /账号已变化/]) {
      await actions.download()
      assert.match(actions.exportError.value, error)
    }
    const last = actions.download()
    session.user = { id: 8 }
    await last
  })
  assert.deepEqual(downloads, [])
})

test('统计明确展示删除范围与保留范围，不能靠多余空格或前缀启用清空', async t => {
  const { html, calls } = await render(t, () => Response.json(stats), async actions => {
    actions.confirmText.value = '确认删除'
    await actions.submit()
    await actions.loadPreview()
    for (const word of ['', '确认', '确认删除 ', ' 确认删除', '确认删除!']) {
      actions.confirmText.value = word
      assert.equal(actions.canClear.value, false)
      await actions.submit()
    }
  })
  assert.deepEqual(calls.map(({ method, url }) => [method, url]), [['GET', '/api/data-management/stats/']])
  assert.match(html, /128 条交易（含转移）.*3 个定投计划.*4 个渠道.*46 条快照（含期初基准）和 1 条行情同步记录/s)
  assert.match(html, /赎回回单 2 条/)
  assert.match(html, /外观和数据源开关也会保留/)
  assert.match(html, /交易状态记录 3 条/)
  assert.match(html, /定投核对记录 0 条/)
  assert.match(html, /定投创建请求 5 条/)
  assert.match(html, /预置渠道、个人别名和私有渠道。系统预置目录会保留/)
  assert.match(html, /保留资产字典及全部价格、汇率（含手工录入）/)
  assert.match(html, /此操作不可恢复/)
  assert.match(html, /class="primary-button danger" disabled/)
})

test('取消后旧统计不能覆盖新确认框，统计异常或用户不匹配时禁用提交', async t => {
  const first = Promise.withResolvers()
  const { calls, routes } = await render(t, (_, number) => {
    if (number === 1) return first.promise
    if (number === 2) return new Response(null, { status: 503 })
    if (number === 3) return Response.json({ ...stats, transactions: null })
    return Response.json({ ...stats, user_id: 8 })
  }, async actions => {
    const pending = actions.loadPreview()
    actions.cancel()
    await actions.loadPreview()
    assert.match(actions.error.value, /503/)
    await actions.loadPreview()
    assert.match(actions.error.value, /完整的账本统计/)
    await actions.loadPreview()
    first.resolve(Response.json(stats))
    await pending
    assert.match(actions.error.value, /账号已变化/)
    actions.confirmText.value = '确认删除'
    await actions.submit()
  })
  assert.deepEqual(calls.map(c => c.method), ['GET', 'GET', 'GET', 'GET'])
  assert.deepEqual(routes, [])
})

test('数据源操作未结束时禁用清空，避免在删除期间发起同步', async t => {
  const { calls, html } = await render(t, () => Response.json(stats), async actions => {
    actions.openClear()
    await actions.loadPreview()
    actions.confirmText.value = '确认删除'
    await actions.submit()
  }, { sourcePending: true })
  assert.deepEqual(calls, [])
  assert.match(html, /class="ghost-button danger" disabled[^>]*>清空所有数据/)
  assert.match(html, /请等待数据源操作完成/)
})

test('丢失清空回执后只重读统计，重新输入前不得重发', async t => {
  const { routes, calls } = await render(t, method => {
    if (method === 'POST') throw new TypeError('网络中断')
    return Response.json(stats)
  }, async actions => {
    await actions.loadPreview()
    actions.confirmText.value = '确认删除'
    await actions.submit()
    assert.match(actions.error.value, /未收到清空结果/)
    assert.equal(actions.confirmText.value, '')
    await actions.submit()
    await actions.loadPreview()
    await actions.submit()
  })
  assert.deepEqual(calls.map(c => c.method), ['GET', 'POST', 'GET'])
  assert.deepEqual(routes, [])
})

test('精确确认只 POST 一次，清理当前账本遗留状态，用实际删除计数回到总览', async t => {
  const values = new Map()
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  } })
  t.after(() => { delete globalThis.localStorage })
  const { calls, routes } = await render(t, method => Response.json(
    method === 'POST' ? { ...stats, transactions: 129, sip_create_requests: 6 } : stats,
  ), async actions => {
    ledger.publishLedgerReceipt(session.user, { id: 42 })
    rememberChannel(7, 12)
    rememberChannel(8, 34)
    await actions.loadPreview()
    actions.confirmText.value = '确认删除'
    await Promise.all([actions.submit(), actions.submit()])
  })
  assert.equal(calls.length, 2)
  const post = calls[1]
  assert.equal(post.method, 'POST')
  assert.equal(post.url, '/api/data-management/clear/')
  assert.equal(calls[0].headers.get('X-User-Id'), '7')
  assert.equal(calls[0].cache, 'no-store')
  assert.equal(post.headers.get('X-User-Id'), '7')
  assert.equal(post.headers.get('X-CSRFToken'), 'test')
  assert.deepEqual(JSON.parse(post.body), { confirm_text: '确认删除', user_id: 7 })
  assert.deepEqual(routes, [{ name: 'home' }])
  assert.equal(ledger.ledgerReceipt.value, null)
  assert.equal(ledger.clearReceipt.value.transactions, 129)
  assert.equal(ledger.clearReceipt.value.sip_create_requests, 6)
  assert.equal(lastChannel(7), null)
  assert.equal(lastChannel(8), 34)
  session.user = { id: 8 }
  assert.equal(ledger.clearReceipt.value, null)
})

test('缺少关联表计数时拒绝预览，清空回执不完整时只允许重新核对', async t => {
  const { calls, routes } = await render(t, (_, n) => Response.json(
    n === 2 ? stats : n === 1 ? { ...stats, sip_create_requests: undefined } : { ...stats, snapshot_price_dependencies: undefined },
  ), async actions => {
    await actions.loadPreview()
    assert.match(actions.error.value, /完整的账本统计/)
    assert.equal(actions.preview.value, null)
    await actions.loadPreview()
    actions.confirmText.value = '确认删除'
    await actions.submit()
    assert.match(actions.error.value, /未收到清空结果/)
    await actions.submit()
  })
  assert.deepEqual(calls.map(c => c.method), ['GET', 'GET', 'POST'])
  assert.deepEqual(routes, [])
  assert.equal(ledger.clearReceipt.value, null)
})

test('账号切换时迟到的清空回执不会跳转或影响新账本', async t => {
  const { routes } = await render(t, method => {
    if (method === 'POST') {
      session.user = { id: 8 }
      ledger.publishLedgerReceipt(session.user, { id: 83 })
    }
    return Response.json(stats)
  }, async actions => {
    await actions.loadPreview()
    actions.confirmText.value = '确认删除'
    await actions.submit()
  })
  assert.deepEqual(routes, [])
  assert.equal(ledger.clearReceipt.value, null)
  assert.equal(ledger.ledgerReceipt.value.id, 83)
})
