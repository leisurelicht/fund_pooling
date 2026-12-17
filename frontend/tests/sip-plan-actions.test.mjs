import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate as settle } from 'node:timers/promises'
import { createRenderer, h } from 'vue'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { useSIPPlanPage } = await server.ssrLoadModule('/src/composables/useSIPPlanPage.ts')
const { useSIPPlanEditor } = await server.ssrLoadModule('/src/composables/useSIPPlanEditor.ts')
const { useSIPPlanStatus } = await server.ssrLoadModule('/src/composables/useSIPPlanStatus.ts')
const { rememberCreate, pendingCreate } = await server.ssrLoadModule('/src/stores/sips.ts')
const { ledgerRevision } = await server.ssrLoadModule('/src/stores/ledger.ts')
const plan = { id: 25, version: 'v1', asset_name: '指数基金', channel_name: '银行', status: 'active' }

const renderer = createRenderer({
  createElement: () => ({}), createComment: () => ({}),
  insert() {}, remove() {}, parentNode() {}, nextSibling() {},
})

async function mount(t, respond) {
  globalThis.document = { cookie: 'csrftoken=test' }
  const requests = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    const query = Object.fromEntries(new URL(url, 'https://example.invalid').searchParams)
    requests.push({ query, ...init })
    return respond(query, init) ?? Response.json({ count: 1, results: [plan] })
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
    rememberCreate(7, null)
    delete globalThis.document
  })
  await settle()
  return state
}

test('创建回执核对迟到不会让用户离开新选页面，重试仍沿用原请求键', async t => {
  const first = Promise.withResolvers()
  rememberCreate(7, { key: 'intent' })
  let attempts = 0
  const { page, editor, requests } = await mount(t, query => {
    if (query.create_request_id && attempts++ === 0) return first.promise
  })
  page.goToPage(2)
  first.resolve(Response.json({ count: 1, results: [plan] }))
  await settle()
  assert.equal(page.page.value, 2)
  assert.equal(editor.recovered.value, null)
  assert.deepEqual(requests.map(r => r.query), [{ page: '1' }, { create_request_id: 'intent' }, { page: '2' }])
  editor.openForm()
  await settle()
  assert.equal(editor.recovered.value.id, plan.id)
  assert.deepEqual(requests.at(-2).query, { create_request_id: 'intent' })
  assert.deepEqual(requests.at(-1).query, { locate: '25' })
  editor.saved(plan.id)
  assert.equal(pendingCreate(7), null)
  assert.equal(editor.formOpen.value, false)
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
