import assert from 'node:assert/strict'
import test from 'node:test'
import { createSSRApp, effectScope } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createMemoryHistory, createRouter, routerKey } from 'vue-router'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer({ userId: 1 })
const { ledgerReceipt, ledgerRevision, publishLedgerReceipt } = await server.ssrLoadModule('/src/stores/ledger.ts')
const { useEntrySubmission } = await server.ssrLoadModule('/src/composables/useEntrySubmission.ts')
const { ApiError } = await server.ssrLoadModule('/src/api/client.ts')
const { session } = await server.ssrLoadModule('/src/auth/session.ts')

function mockPost(t, respond) {
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { delete globalThis.document })
  t.mock.method(globalThis, 'fetch', respond)
}

test('切换登录用户时同步清空账本状态，忽略上次会话迟到的回执', t => {
  session.user = { id: 1 }
  t.after(() => { session.user = null })
  const owner = session.user
  publishLedgerReceipt(owner, { id: 42 })
  assert.equal(ledgerRevision.value, 1)
  assert.equal(ledgerReceipt.value.id, 42)

  session.user = { id: 2 }
  assert.equal(ledgerRevision.value, 0)
  assert.equal(ledgerReceipt.value, null)
  publishLedgerReceipt(owner, { id: 43 })
  assert.equal(ledgerRevision.value, 0)
  assert.equal(ledgerReceipt.value, null)
})

test('买入回执丢失后不能用修改后的金额提交，原样重试复用首次请求键', async t => {
  const { default: RecordEntry } = await server.ssrLoadModule('/src/components/entry/RecordEntry.vue')
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/transactions', name: 'transactions', component: {} }],
  })
  session.user = { id: 1 }
  t.after(() => { session.user = null })
  const posts = []
  mockPost(t, async (_, options) => {
    posts.push(JSON.parse(options.body))
    if (posts.length === 1) throw new TypeError('网络中断')
    return Response.json({ id: 1, amount: posts[0].amount })
  })
  let entry
  const app = createSSRApp({
    ...RecordEntry,
    async setup(props, ctx) {
      entry = RecordEntry.setup(props, ctx)
      entry.openEntry()
      entry.type.value = 'buy'
      Object.assign(entry.form, { asset: { code: 'F', currency: 'CNY' }, channel: { id: 1 }, amount: '500' })
      await entry.submit()
      return entry
    },
  })
  app.use(router)
  const ctx = {}
  await renderToString(app, ctx)
  const html = ctx.teleports.body
  assert.match(html, /<fieldset[^>]*disabled/)
  assert.match(html, /按原内容重试/)
  assert.match(html, /href="\/transactions\?type=buy&amp;asset_code=F&amp;date_from=/)
  assert.match(html, /target="_blank"/)
  assert.ok(posts[0].client_request_id)
  assert.equal(entry.pending.value.amount, '500')
  entry.form.amount = '300'
  await entry.submit()
  assert.equal(posts.length, 1)
  assert.equal(ledgerReceipt.value, null)

  await Promise.all([entry.retry(), entry.retry()])
  assert.deepEqual(posts, [posts[0], posts[0]])
  assert.deepEqual(ledgerReceipt.value, { id: 1, amount: '500' })
  assert.equal(entry.pending.value, null)
  assert.equal(entry.show.value, false)
})

test('已归档渠道仅能显式补记原计划，切回普通录入及切换场所同步清除旧渠道和计划', async t => {
  const { useRecordEntry } = await server.ssrLoadModule('/src/composables/useRecordEntry.ts')
  const scope = effectScope()
  t.after(() => scope.stop())
  const posts = []
  mockPost(t, async (_, options) => {
    posts.push(JSON.parse(options.body))
    return Response.json({ id: 3 })
  })
  const entry = scope.run(() => useRecordEntry(() => {}))
  entry.open()
  entry.type.value = 'buy'
  const form = entry.form
  const archived = { id: 2, is_archived: true }
  form.asset = { code: 'F', is_listed: true, currency: 'CNY' }
  form.amount = '300'
  form.channel = archived
  form.sip_plan_id = 22
  await entry.submit()
  form.archivedDeduction = true
  assert.equal(form.channel, null)
  assert.equal(form.sip_plan_id, null)
  form.channel = archived
  await entry.submit()
  assert.deepEqual(posts, [])
  form.sip_plan_id = 22
  await entry.submit()
  assert.equal(posts.length, 1)
  assert.equal(posts[0].channel_id, 2)
  assert.equal(posts[0].sip_plan_id, 22)
  form.archivedDeduction = false
  assert.equal(form.channel, null)
  assert.equal(form.sip_plan_id, null)
  form.archivedDeduction = true
  form.channel = archived
  form.sip_plan_id = 22
  form.venue = 'exchange'
  assert.equal(form.archivedDeduction, false)
  assert.equal(form.channel, null)
  assert.equal(form.sip_plan_id, null)
})

test('分红及转移遇到 503 保留原请求，重试被限流后仍不能修改原内容', async () => {
  for (const payload of [
    { type: 'cash_dividend', amount: '10', client_request_id: 'A' },
    { from_channel_id: 1, to_channel_id: 2, shares: '50', client_request_id: 'B' },
  ]) {
    const posts = []
    const entry = useEntrySubmission(async data => {
      posts.push(data)
      if (posts.length === 1) throw new ApiError(503, '服务故障')
      if (posts.length === 2) throw new ApiError(429, '稍后重试')
      return data
    }, row => assert.deepEqual(row, payload))
    await entry.save(payload)
    await entry.retry()
    assert.equal(entry.error.value, '稍后重试')
    await entry.save({ ...payload, asset_code: '变更' })
    assert.equal(posts.length, 2)
    await entry.retry()
    assert.deepEqual(posts, [payload, payload, payload])
  }
})

test('明确的校验错误允许修改后再提交', async () => {
  const saved = []
  const entry = useEntrySubmission(async data => {
    if (data.amount === '0') throw new ApiError(400, '金额无效')
    return data
  }, row => saved.push(row))
  await entry.save({ amount: '0' })
  assert.equal(entry.error.value, '金额无效')
  assert.equal(entry.pending.value, null)
  await entry.save({ amount: '300' })
  assert.deepEqual(saved, [{ amount: '300' }])
})

test('总览缺价或缺汇时区分可估值市值和全部持仓成本，行情齐全后隐藏说明', async t => {
  const { default: SummaryStrip } = await server.ssrLoadModule('/src/components/overview/SummaryStrip.vue')
  const summary = { cost_basis: '9384.98', total_market_value: '6079.89', price_missing: 0, fx_missing: 0 }
  t.mock.method(globalThis, 'fetch', async () => Response.json(summary))
  for (const [priceMissing, fxMissing] of [[1, 0], [0, 1], [0, 0]]) {
    summary.price_missing = priceMissing
    summary.fx_missing = fxMissing
    const app = createSSRApp({
      ...SummaryStrip,
      async setup(props, ctx) {
        const state = SummaryStrip.setup(props, ctx)
        await state.refresh()
        return state
      },
    })
    app.provide(routerKey, {})
    const text = (await renderToString(app)).replace(/<[^>]+>/g, '')
    assert.match(text, /剩余持仓成本\s*¥9,384\.98/)
    assert.match(text, /总资产\s*¥6,079\.89/)
    assert.equal(text.includes('仅计入可估值的持仓'), Boolean(priceMissing || fxMissing))
    assert.equal(text.includes('含暂时无法估值的持仓'), Boolean(priceMissing || fxMissing))
  }
})

test('西半球浏览器按原自然日展示价格和汇率，刷新失败时标注上次数据并提供重试', async t => {
  const previousTZ = process.env.TZ
  process.env.TZ = 'America/Los_Angeles'
  t.after(() => {
    if (previousTZ === undefined) delete process.env.TZ
    else process.env.TZ = previousTZ
  })
  const { default: SummaryStrip } = await server.ssrLoadModule('/src/components/overview/SummaryStrip.vue')
  t.mock.method(globalThis, 'fetch', async () => new Response(null, { status: 503 }))
    .mock.mockImplementationOnce(async () => Response.json({
      total_market_value: '500', price_as_of: '2026-12-09', fx_as_of: '2026-01-01',
    }))
  const app = createSSRApp({
    ...SummaryStrip,
    async setup(props, ctx) {
      const state = SummaryStrip.setup(props, ctx)
      await state.refresh()
      await state.refresh(true)
      return state
    },
  })
  app.provide(routerKey, {})
  const html = await renderToString(app)
  assert.match(html, /价格更新至 12月9日/)
  assert.match(html, /汇率更新至 1月1日/)
  assert.match(html, /500\.00/)
  assert.match(html, /仍显示上次数据/)
  assert.match(html, /重试/)
})

test('退出失败保留页面与重试入口，重试成功后清除用户并进入登录页', async t => {
  const { default: App } = await server.ssrLoadModule('/src/App.vue')
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/login', name: 'login', component: {}, meta: { public: true } },
      { path: '/:pathMatch(.*)*', component: { render: () => '受保护的页面' } },
    ],
  })
  await router.push('/')
  session.user = { id: 1, username: 'test' }
  let attempts = 0
  mockPost(t, async () => new Response(null, { status: ++attempts === 1 ? 503 : 204 }))
  let state
  const app = createSSRApp({
    ...App,
    async setup(props, ctx) {
      state = App.setup(props, ctx)
      await state.handleLogout()
      return state
    },
  })
  app.use(router)
  const html = await renderToString(app)
  assert.equal(session.user.id, 1)
  assert.match(html, /受保护的页面/)
  assert.match(html, /无法确认退出结果/)
  assert.match(html, /重试退出/)
  await state.handleLogout()
  assert.equal(session.user, null)
  assert.equal(router.currentRoute.value.name, 'login')
})

test('旧页面退出遭遇账号变化，隐藏旧账本，不显示重试入口或跳转到登录页', async t => {
  const { default: App } = await server.ssrLoadModule('/src/App.vue')
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/login', name: 'login', component: {}, meta: { public: true } },
      { path: '/', component: { render: () => '旧账本' } },
    ],
  })
  await router.push('/')
  mockPost(t, async () => Response.json({ code: 'session_user_changed' }, { status: 403 }))
  const app = createSSRApp({
    ...App,
    async setup(props, ctx) {
      const state = App.setup(props, ctx)
      await state.handleLogout()
      return state
    },
  })
  app.use(router)
  const html = await renderToString(app)
  assert.match(html, /登录账号已变化/)
  assert.match(html, /刷新页面/)
  assert.doesNotMatch(html, /旧账本|重试退出/)
  assert.equal(session.user, null)
  assert.equal(router.currentRoute.value.path, '/')
})
