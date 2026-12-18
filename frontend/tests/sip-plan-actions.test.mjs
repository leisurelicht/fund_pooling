import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate as settle } from 'node:timers/promises'
import { createRenderer, h } from 'vue'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { useSIPPlanPage } = await server.ssrLoadModule('/src/composables/useSIPPlanPage.ts')
const { useSIPPlanEditor } = await server.ssrLoadModule('/src/composables/useSIPPlanEditor.ts')
const { useSIPPlanStatus } = await server.ssrLoadModule('/src/composables/useSIPPlanStatus.ts')
const { session } = await server.ssrLoadModule('/src/auth/session.ts')
const { ledgerRevision, publishClearReceipt } = await server.ssrLoadModule('/src/stores/ledger.ts')
const plan = { id: 25, version: 'v1', asset_name: '指数基金', channel_name: '银行', status: 'active' }

const renderer = createRenderer({
  createElement: () => ({}), createComment: () => ({}),
  insert() {}, remove() {}, parentNode() {}, nextSibling() {},
})

async function mount(t, respond) {
  session.user = { id: 7 }
  globalThis.document = { cookie: 'csrftoken=test' }
  const requests = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    const query = Object.fromEntries(new URL(url, 'https://example.invalid').searchParams)
    requests.push({ query, url, ...init })
    return respond(query, init, url) ?? Response.json(url.endsWith('/create-requests/') ? [] : { count: 1, results: [plan] })
  })
  let state
  const app = renderer.createApp({
    setup() {
      const page = useSIPPlanPage()
      state = { page, editor: useSIPPlanEditor(7, page), status: useSIPPlanStatus(page), requests }
      return () => h('section')
    },
  })
  app.mount({})
  t.after(() => {
    app.unmount()
    session.user = null
    delete globalThis.document
  })
  await settle()
  return state
}

test('刷新只查询服务端待确认请求，旧浏览器回执和迟到响应都不触发创建或跳页', async t => {
  let storageReads = 0
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
    getItem() { storageReads++; return '{"key":"stale"}' },
    removeItem() { throw new Error('cannot delete') },
  } })
  t.after(() => { delete globalThis.sessionStorage })
  const first = Promise.withResolvers()
  const { page, editor, requests } = await mount(t, (_, __, url) => {
    if (url.endsWith('/create-requests/')) return first.promise
  })
  editor.openForm()
  assert.equal(editor.formOpen.value, false)
  page.goToPage(2)
  first.resolve(Response.json([
    { id: 'pending-1', status: 'pending' }, { id: 'pending-2', status: 'pending' }, { id: 'old', status: 'expired' },
  ]))
  await settle()
  assert.equal(storageReads, 0)
  assert.equal(page.page.value, 2)
  assert.deepEqual(editor.pending.value.map(row => row.id), ['pending-1', 'pending-2'])
  assert.deepEqual(requests.map(r => r.query), [{ page: '1' }, {}, { page: '2' }])
  assert.ok(requests.every(r => r.method === 'GET'))
  editor.openForm(null, editor.pending.value[1])
  assert.equal(editor.recovery.value.id, 'pending-2')
  editor.closeForm(plan.id, '已创建')
  await settle()
  assert.deepEqual(requests.at(-1).query, { locate: '25' })
  assert.equal(page.statusMessage.value, '已创建')
  assert.equal(editor.formOpen.value, false)
})

test('核对服务不可用时暂缓新建，恢复后可另建，清空后迟到的查询不能恢复旧请求', async t => {
  const old = Promise.withResolvers()
  let count = 0
  const { editor } = await mount(t, (_, __, url) => {
    if (!url.endsWith('/create-requests/')) return
    if (++count === 1) return new Response(null, { status: 503 })
    if (count === 2) return Response.json([{ id: 'keep', status: 'pending' }])
    return old.promise
  })
  assert.match(editor.lookupError.value, /无法核对/)
  editor.openForm()
  assert.equal(editor.formOpen.value, false)
  await editor.loadRequests()
  editor.openForm()
  assert.equal(editor.recovery.value, null)
  assert.equal(editor.formOpen.value, true)
  editor.closeForm()
  publishClearReceipt(session.user, { user_id: 7 })
  old.resolve(Response.json([{ id: 'gone', status: 'pending' }]))
  await settle()
  assert.deepEqual(editor.pending.value, [])
  assert.equal(editor.checking.value, false)
  assert.equal(editor.formOpen.value, false)
})

test('切回标签页时同时更新已建计划与待确认列表，另一标签页已创建的计划不会消失', async t => {
  globalThis.window = new EventTarget()
  t.after(() => { delete globalThis.window })
  let confirmed = false
  const { editor, page, requests } = await mount(t, (_, __, url) => {
    if (url.endsWith('/create-requests/')) return Response.json(confirmed ? [] : [{ id: 'pending', status: 'pending' }])
    return Response.json(confirmed ? { count: 1, results: [plan] } : { count: 0, results: [] })
  })
  assert.equal(editor.pending.value.length, 1)
  assert.equal(page.result.value.count, 0)
  confirmed = true
  window.dispatchEvent(new Event('focus'))
  await settle()
  assert.equal(editor.pending.value.length, 0)
  assert.equal(page.result.value.results[0].id, plan.id)
  assert.ok(requests.every(row => row.method === 'GET'))
})

test('状态修改只提交一次并携带计划版本，翻页后的迟到回执保留当前页面', async t => {
  const update = Promise.withResolvers()
  const { page, status, requests } = await mount(t, (_, init) => {
    if (init.method === 'PATCH') return update.promise
  })
  const first = status.changeStatus(plan, 'paused')
  await status.changeStatus(plan, 'paused')
  await settle()
  assert.ok(status.changing.value.has(plan.id))
  page.goToPage(3)
  update.resolve(Response.json({ ...plan, status: 'paused' }))
  await first
  await settle()
  const writes = requests.filter(r => r.method === 'PATCH')
  assert.equal(writes.length, 1)
  assert.equal(writes[0].headers.get('X-SIP-Plan-Version'), 'v1')
  assert.equal(page.page.value, 3)
  assert.deepEqual(requests.at(-1).query, { page: '3' })
  assert.equal(page.statusMessage.value, '')
  assert.equal(status.changing.value.size, 0)
})

test('定投状态更新丢失回执后查询实际结果，交易变化后刷新原计划的定位页', async t => {
  const { status, requests } = await mount(t, (query, init) => {
    if (init.method === 'PATCH') throw new Error('response lost')
    if (query.locate) return Response.json({ count: 1, results: [{ ...plan, status: 'paused' }] })
  })
  await status.changeStatus(plan, 'paused')
  await settle()
  const issue = status.statusIssues.get(plan.id)
  assert.match(issue.message, /未收到成功回执/)
  assert.match(issue.verification, /已核对.*暂停/)
  assert.equal(issue.checking, false)
  const before = requests.length
  ledgerRevision.value++
  await settle()
  assert.equal(requests.length, before + 1)
  assert.deepEqual(requests.at(-1).query, { locate: '25' })
})
