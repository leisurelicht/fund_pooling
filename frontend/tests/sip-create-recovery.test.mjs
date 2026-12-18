import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate as settle } from 'node:timers/promises'
import { createRenderer, h } from 'vue'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { useSIPCreation } = await server.ssrLoadModule('/src/composables/useSIPCreation.ts')
const { session } = await server.ssrLoadModule('/src/auth/session.ts')
const { publishClearReceipt } = await server.ssrLoadModule('/src/stores/ledger.ts')
const terms = {
  asset_code: 'ABC', channel_id: 12, start_date: '2026-12-17', amount: '500.00',
  frequency: 'daily', deduction_day: null, on_non_trading: 'postpone',
  end_type: 'unlimited', end_count: null, end_date: null,
}
const intent = { id: 'from-server', terms, status: 'pending', plan_id: null }
const completed = { ...intent, status: 'completed', plan_id: 41 }
const plan = { id: 41, channel_id: 12 }

const renderer = createRenderer({
  createElement: () => ({}), createComment: () => ({}),
  insert() {}, remove() {}, parentNode() {}, nextSibling() {},
})

async function mount(t, responses, initial = null) {
  session.user = { id: 7 }
  globalThis.document = { cookie: 'csrftoken=test' }
  const requests = []
  const finished = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    requests.push({ url, ...init })
    const result = responses.shift()
    if (result instanceof Error) throw result
    if (result instanceof Response || result instanceof Promise) return result
    return Response.json(result)
  })
  let state
  const app = renderer.createApp({
    setup() {
      state = useSIPCreation(7, initial, (id, message) => finished.push({ id, message }))
      return () => h('section')
    },
  })
  app.mount({})
  let mounted = true
  function unmount() {
    if (mounted) app.unmount()
    mounted = false
  }
  t.after(() => {
    unmount()
    session.user = null
    delete globalThis.document
  })
  await settle()
  return { state, requests, finished, unmount }
}

test('连按保存只登记一次，按服务端编号确认一次', async t => {
  const confirmation = Promise.withResolvers()
  const { state, requests, finished } = await mount(t, [intent, confirmation.promise])
  const first = state.submit(terms)
  await state.submit(terms)
  await settle()
  assert.equal(state.busy.value, true)
  assert.equal(state.intent.value, null)
  confirmation.resolve(Response.json(plan))
  await first
  assert.deepEqual(requests.map(r => r.method), ['POST', 'POST'])
  assert.ok(requests[0].url.endsWith('/sips/create-requests/'))
  assert.match(requests[0].headers.get('Idempotency-Key'), /^[0-9a-f-]{36}$/)
  assert.deepEqual(JSON.parse(requests[0].body), terms)
  assert.deepEqual(JSON.parse(requests[1].body), { request_id: intent.id })
  assert.deepEqual(finished.map(row => row.id), [plan.id])
})

test('已知登记校验失败允许修正，原登记没有触发确认', async t => {
  const { state, requests, finished } = await mount(t, [
    Response.json({ amount: ['请填写正确金额'] }, { status: 400 }), intent, plan,
  ])
  await state.submit({ ...terms, amount: '0' })
  assert.equal(state.error.value, '请填写正确金额')
  assert.equal(state.registration.value, null)
  assert.equal(requests.length, 1)
  await state.submit(terms)
  assert.notEqual(requests[0].headers.get('Idempotency-Key'), requests[1].headers.get('Idempotency-Key'))
  assert.equal(finished[0].id, plan.id)
})

test('登记回执丢失时只用相同键和条款重新登记，用户确认之前不创建', async t => {
  const { state, requests, finished } = await mount(t, [new Error('lost'), intent, plan])
  await state.submit(terms)
  assert.match(state.error.value, /未收到登记回执/)
  await state.submit({ ...terms, amount: '900' })
  await state.check()
  assert.equal(requests.length, 2)
  assert.equal(requests[0].headers.get('Idempotency-Key'), requests[1].headers.get('Idempotency-Key'))
  assert.equal(requests[0].body, requests[1].body)
  assert.equal(state.intent.value.id, intent.id)
  assert.equal(finished.length, 0)
  await state.resolve('confirm')
  assert.deepEqual(JSON.parse(requests[2].body), { request_id: intent.id })
  assert.equal(finished[0].id, plan.id)
})

test('确认已成功但回执丢失，直接定位原计划', async t => {
  const { state, requests, finished } = await mount(t, [intent, new Error('lost'), completed])
  await state.submit(terms)
  assert.deepEqual(requests.map(r => r.method), ['POST', 'POST', 'GET'])
  assert.ok(requests[2].url.endsWith('/create-requests/from-server/'))
  assert.equal(finished[0].id, plan.id)
})

test('确认与核对均超时，恢复前禁止再写，重试只发原编号', async t => {
  const { state, requests, finished } = await mount(t, [
    intent, new Error('lost'), new Error('offline'), intent, plan,
  ])
  await state.submit(terms)
  assert.equal(state.needsCheck.value, true)
  await state.resolve('confirm')
  await state.resolve('cancel')
  assert.equal(requests.length, 3)
  await state.check()
  assert.equal(state.needsCheck.value, false)
  await state.resolve('confirm')
  assert.deepEqual(requests.map(r => r.method), ['POST', 'POST', 'GET', 'GET', 'POST'])
  assert.equal(requests[1].body, requests[4].body)
  assert.equal(finished[0].id, plan.id)
})

test('放弃回执丢失后核对已放弃，不再确认', async t => {
  const { state, requests, finished } = await mount(t, [
    intent, new Error('lost'), { ...intent, status: 'cancelled' },
  ], intent)
  assert.deepEqual(requests.map(r => r.method), ['GET'])
  await Promise.all([state.resolve('cancel'), state.resolve('confirm')])
  await state.resolve('confirm')
  assert.deepEqual(requests.map(r => r.method), ['GET', 'DELETE', 'GET'])
  assert.equal(finished[0].id, undefined)
  assert.match(finished[0].message, /已放弃/)
})

test('另一标签页已确认，放弃遇到冲突后核对并定位原计划', async t => {
  const { state, requests, finished } = await mount(t, [
    intent, new Response(null, { status: 409 }), completed,
  ], intent)
  await state.resolve('cancel')
  assert.deepEqual(requests.map(r => r.method), ['GET', 'DELETE', 'GET'])
  assert.equal(finished[0].id, plan.id)
  assert.match(finished[0].message, /已创建/)
})

test('弹窗重新获得焦点时先核对，其他标签页已放弃则关闭并禁用旧操作', async t => {
  globalThis.window = new EventTarget()
  t.after(() => { delete globalThis.window })
  const { state, requests, finished } = await mount(t, [intent, { ...intent, status: 'cancelled' }], intent)
  window.dispatchEvent(new Event('focus'))
  await state.resolve('confirm')
  await settle()
  assert.match(finished[0].message, /已放弃/)
  assert.deepEqual(requests.map(r => r.method), ['GET', 'GET'])
})

for (const [reason, result, expected] of [
  ['到期', { ...intent, status: 'expired' }, /已过期/],
  ['账本已清空', new Response(null, { status: 404 }), /找不到/],
]) {
  test(`打开核对框时请求已失效（${reason}），不能提交`, async t => {
    const { state, requests, finished } = await mount(t, [result], intent)
    await state.resolve('confirm')
    assert.deepEqual(requests.map(r => r.method), ['GET'])
    assert.match(finished[0].message, expected)
  })
}

for (const change of ['离开表单', '切换账号', '清空账本']) {
  test(`登记期间${change}，迟到的回执不能自动确认`, async t => {
    const registration = Promise.withResolvers()
    const { state, requests, finished, unmount } = await mount(t, [registration.promise])
    const write = state.submit(terms)
    await settle()
    if (change === '离开表单') unmount()
    if (change === '切换账号') session.user = { id: 8 }
    if (change === '清空账本') publishClearReceipt(session.user, { user_id: 7 })
    registration.resolve(Response.json(intent))
    await write
    assert.equal(requests.length, 1)
    assert.equal(state.intent.value, null)
    assert.equal(finished.length, 0)
  })
}
