import assert from 'node:assert/strict'
import test from 'node:test'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer({ userId: 1 })
const { default: Manager } = await server.ssrLoadModule('/src/components/settings/FxRateManager.vue')
const auto = { date: '2026-11-20', base: 'USD', quote: 'CNY', rate: '7.100000', source: 'auto' }
const manual = { ...auto, rate: '7.250000', source: 'manual' }
const older = { ...manual, date: '2026-11-19' }
const page = results => ({ count: results.length, next: null, previous: null, results })

async function setup(t, respond, initial = []) {
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { delete globalThis.document })
  const calls = []
  let form
  let changes = 0
  t.mock.method(globalThis, 'fetch', (path, { method, headers, body }) => {
    const url = new URL(path, 'http://local')
    const call = { method, path: url.pathname, query: Object.fromEntries(url.searchParams),
      csrf: headers.get('X-CSRFToken'), body: body && JSON.parse(body) }
    calls.push(call)
    return respond(call)
  })
  const html = await renderToString(h({
    ...Manager,
    setup(props, ctx) {
      form = Manager.setup(props, ctx)
      form.list.value = page(initial)
      return form
    },
  }, { disabled: false, onChanged: () => { changes++ } }))
  return { form, calls, html, changes: () => changes }
}

test('汇率列表展示完整数值和来源，只有手工行提供删除', async t => {
  const { html, form } = await setup(t, null, [auto, older])
  const [, first, second] = html.match(/<tr\b[^>]*>.*?<\/tr>/gs)
  assert.match(first, /2026-11-20.*USD\/CNY.*7.100000.*自动.*覆盖/s)
  assert.doesNotMatch(first, /删除/)
  assert.match(second, /2026-11-19.*7.250000.*手工.*修改.*删除/s)
  assert.match(html, /所有账本共享汇率/)
  assert.match(html, /自动重算受影响的历史快照和收益.*成交汇率保持不变/)
  await form.open(auto, true)
  assert.equal(form.deleting.value, false)
})

test('手工覆盖按十进制提交，校验上限、正数、位数与未来日期，保存成功后通知刷新设置', async t => {
  const { form, calls, changes } = await setup(t, ({ method }) =>
    Response.json(method === 'POST' ? manual : page([manual])), [auto])
  await form.open()
  assert.equal(form.base.value, 'USD')
  assert.match(form.date.value, /^\d{4}-\d\d-\d\d$/)
  form.rate.value = '7.2500'
  form.date.value = '9999-12-31'
  await form.submit()
  assert.match(form.formError.value, /日期/)
  form.date.value = manual.date
  for (const bad of ['0', '-1', '0.000000', '0.0000001', '1e6', '1000000000000', '']) {
    form.rate.value = bad
    await form.submit()
    assert.match(form.formError.value, /大于零/)
  }
  assert.equal(calls.length, 0)
  form.rate.value = ' 7.2500 '
  await Promise.all([form.submit(), form.submit()])
  assert.deepEqual(calls.map(c => c.method), ['POST', 'GET'])
  assert.equal(calls[0].path, '/api/market-data/fx-rates/')
  assert.equal(calls[0].csrf, 'test')
  assert.deepEqual(calls[0].body, { date: manual.date, base: 'USD', quote: 'CNY', rate: '7.250000' })
  assert.equal(changes(), 1)
  assert.deepEqual(form.list.value.results, [manual])
  assert.match(form.notice.value, /2026-11-20.*USD\/CNY.*7.250000/)
  await form.refresh()
  assert.match(form.notice.value, /已保存/)
  await form.refresh(1)
  assert.equal(form.notice.value, '')
})

test('其他外币自动转大写，保留最大 18 位十进制精度，拒绝人民币及错误代码', async t => {
  const { form, calls } = await setup(t, () => Response.json(page([])))
  await form.open()
  form.base.value = ''
  form.rate.value = '999999999999.999999'
  for (const invalid of ['cny', 'CNY', '1XD', 'USD/CNY', 'ßd']) {
    form.custom.value = invalid
    await form.submit()
    assert.match(form.formError.value, /外币代码/)
  }
  assert.equal(calls.length, 0)
  form.custom.value = ' eur '
  await form.submit()
  assert.deepEqual(calls[0].body, { base: 'EUR', quote: 'CNY', date: form.date.value, rate: '999999999999.999999' })
})

test('按币种对分页，同步后的刷新优先于旧响应；手工删除只发送主键，末页删空自动回退', async t => {
  let finish
  const { form, calls, changes } = await setup(t, ({ method }) => {
    if (method === 'DELETE') return new Response(null, { status: 204 })
    if (!finish) return new Promise(resolve => { finish = resolve })
    return Response.json(page([older]))
  })
  form.filter.value = 'USD'
  const first = form.refresh(3)
  await form.refresh()
  finish(Response.json(page([auto])))
  await first
  assert.deepEqual(form.list.value.results, [older])
  await form.open(older, true)
  assert.equal(form.deleting.value, true)
  assert.deepEqual(calls.map(c => c.method), ['GET', 'GET'])
  await Promise.all([form.submit(), form.submit()])
  assert.deepEqual(calls.map(c => c.method), ['GET', 'GET', 'DELETE', 'GET'])
  assert.deepEqual(calls[0].query, { base: 'USD', quote: 'CNY', page: '3', page_size: '5' })
  assert.deepEqual(calls[2].query, { base: 'USD', quote: 'CNY', date: older.date })
  assert.equal(calls[2].csrf, 'test')
  assert.equal(calls[3].query.page, '2')
  assert.equal(changes(), 1)
})

test('保存被拒允许修改，成功后加载失败只重读列表，保留保存回执', async t => {
  const responses = [
    Response.json({ rate: ['超出存储范围'] }, { status: 400 }), Response.json(manual),
    new Response(null, { status: 503 }), Response.json(page([manual])),
  ]
  const { form, calls, changes } = await setup(t, () => responses.shift())
  await form.open(auto)
  assert.equal(form.rate.value, auto.rate)
  await form.submit()
  assert.equal(form.formError.value, '超出存储范围')
  assert.equal(changes(), 0)
  form.rate.value = '7.25'
  await form.submit()
  assert.match(form.loadError.value, /重试/)
  await form.load(1)
  assert.match(form.notice.value, /已保存/)
  assert.equal(form.loadError.value, '')
  assert.deepEqual(calls.map(c => c.method), ['POST', 'POST', 'GET', 'GET'])
  assert.equal(changes(), 1)
})

test('确认期间已恢复自动来源，展示冲突原文，服务器获取新状态后不再允许删除', async t => {
  const detail = '自动同步的汇率不可删除'
  const { form, calls } = await setup(t, ({ method }) => method === 'DELETE'
    ? Response.json({ detail }, { status: 409 }) : Response.json(page([auto])), [manual])
  await form.open(manual, true)
  await form.submit()
  assert.equal(form.actionError.value, detail)
  assert.equal(form.notice.value, '')
  assert.deepEqual(form.list.value.results, [auto])
  assert.deepEqual(calls.map(c => c.method), ['DELETE', 'GET'])
})
