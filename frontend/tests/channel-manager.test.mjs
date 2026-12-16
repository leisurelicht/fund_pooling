import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate } from 'node:timers/promises'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { default: ChannelManager } = await server.ssrLoadModule('/src/components/settings/ChannelManager.vue')
const first = { id: 1, name: '支付宝', type: 'third_party', is_default: true, is_archived: false, is_used: false }
const second = { ...first, id: 2, name: '天天基金', is_default: false }
const archived = { ...second, id: 3, is_archived: true }

function page(results, next = null) {
  return { count: results.length, next, previous: null, results }
}

async function setup(t, fetch, initial = null) {
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { delete globalThis.document })
  t.mock.method(globalThis, 'fetch', (path, options) => fetch(new URL(path, 'http://local'), options))
  let form
  const html = await renderToString(h({
    ...ChannelManager,
    setup(props, context) {
      form = ChannelManager.setup(props, context)
      form.result.value = initial
      return form
    },
  }))
  return { form, html }
}

test('设置页保留渠道类型、默认标签、归档行和分页操作', async t => {
  const { html } = await setup(t, null, page([first, second, archived], '/?page=2'))
  assert.match(html, /新建渠道.*渠道列表.*支付宝.*第三方平台.*class="badge".*默认.*使用中.*天天基金.*class="archived".*天天基金.*已归档/s)
  assert.equal(html.match(/class="badge"/g).length, 1)
  assert.match(html, /上一页.*下一页/s)
  assert.match(html, /第三方平台.*银行.*券商.*直销/s)
})

test('新建只发送有效的名称和类型，重复提交只写一次，再按服务端结果显示默认渠道', async t => {
  const rows = []
  const { form } = await setup(t, (url, { method, headers, body }) => {
    assert.match(url.pathname, /\/portfolio\/channels\/$/)
    if (method === 'POST') {
      assert.equal(headers.get('X-CSRFToken'), 'test')
      const row = [first, second][rows.length]
      assert.deepEqual(JSON.parse(body), { name: row.name, type: row.type })
      rows.push(row)
      return Response.json(row, { status: 201 })
    }
    assert.equal(url.searchParams.get('include_archived'), '1')
    assert.equal(url.searchParams.get('page'), '1')
    return Response.json(page(rows))
  })
  for (const name of [' ', '名'.repeat(65)]) {
    form.name.value = name
    await form.save()
  }
  assert.deepEqual(rows, [])
  for (const row of [first, second]) {
    form.open()
    form.name.value = ' ' + row.name + ' '
    await Promise.all([form.save(), form.save()])
    assert.equal(form.savedId.value, row.id)
    assert.deepEqual(form.result.value.results, rows)
  }
  assert.deepEqual(rows, [first, second])
})

test('同名新建跟随主键定位跨页结果，刷新失败重试不会重复写入', async t => {
  const calls = []
  const { form } = await setup(t, (url, { method }) => {
    calls.push(method === 'POST' ? method : url.searchParams.get('page'))
    if (method === 'POST') return Response.json(second, { status: 201 })
    if (calls.length === 2) return Response.json(page([archived], '/?page=2'))
    if (calls.length === 3) return new Response(null, { status: 503 })
    return Response.json(page([second]))
  })
  form.name.value = second.name
  await form.save()
  assert.match(form.notice.value, /天天基金/)
  assert.match(form.loadError.value, /重试/)
  await form.load(form.page.value)
  assert.equal(form.loadError.value, '')
  assert.deepEqual(form.result.value.results, [second])
  assert.deepEqual(calls, ['POST', '1', '2', '2'])
})

test('新建拒绝时显示字段错误，结果不明时提示先核对并仅重读列表', async t => {
  const calls = []
  const { form } = await setup(t, (_, { method }) => {
    calls.push(method)
    if (calls.length === 1) return Response.json({ name: ['渠道名称无效'] }, { status: 400 })
    if (method === 'POST') return new Response(null, { status: 503 })
    return Response.json(page([first]))
  })
  form.name.value = first.name
  await form.save()
  assert.equal(form.formError.value, '渠道名称无效')
  assert.equal(form.name.value, first.name)
  await form.save()
  await setImmediate()
  assert.match(form.formError.value, /核对/)
  assert.deepEqual(calls, ['POST', 'POST', 'GET'])
  assert.deepEqual(form.result.value.results, [first])
})

test('默认与归档操作互斥，已归档只能改名或取消归档', async t => {
  const { html } = await setup(t, null, page([first, second, archived]))
  const [a, b, c] = html.match(/<tr[^>]*>.*?<\/tr>/gs).slice(1)
  assert.match(a, /改名.*归档/s)
  assert.doesNotMatch(a, /设为默认|取消归档/)
  assert.match(b, /改名.*设为默认.*归档/s)
  assert.match(c, /改名.*取消归档/s)
  assert.doesNotMatch(c, /设为默认/)
})

test('改名只提交名称并定位新页，设默认后回首页，归档顺延以重新读取的列表为准', async t => {
  const renamed = { ...second, name: '证券' }
  const current = { ...renamed, is_default: true }
  const old = { ...first, is_default: false }
  const inactive = { ...renamed, is_archived: true }
  const changes = []
  const reads = []
  const responses = [renamed, current, inactive, renamed]
  const pages = [page([first], '/?page=2'), page([renamed]), page([current, old]),
    page([first, inactive]), page([first, renamed])]
  const { form } = await setup(t, (url, { method, body, headers }) => {
    if (method === 'PATCH') {
      assert.match(url.pathname, /\/channels\/2\/$/)
      assert.equal(headers.get('X-CSRFToken'), 'test')
      changes.push(JSON.parse(body))
      return Response.json(responses.shift())
    }
    reads.push(url.searchParams.get('page'))
    return Response.json(pages.shift())
  }, page([first, second]))
  await form.open(second)
  assert.equal(form.name.value, second.name)
  form.name.value = ' 证券 '
  await form.save()
  assert.equal(form.page.value, 2)
  assert.deepEqual(form.result.value.results, [renamed])
  await Promise.all([form.changeStatus(renamed, 'default'), form.changeStatus(renamed, 'archive')])
  assert.equal(form.page.value, 1)
  assert.deepEqual(form.result.value.results, [current, old])
  await form.changeStatus(current, 'archive')
  assert.deepEqual(form.result.value.results, [first, inactive])
  await form.changeStatus(inactive, 'default')
  await form.changeStatus(inactive, 'archive')
  assert.deepEqual(form.result.value.results, [first, renamed])
  assert.deepEqual(changes, [
    { name: '证券' }, { is_default: true }, { is_archived: true }, { is_archived: false },
  ])
  assert.deepEqual(reads, ['1', '2', '1', '1', '1'])
})

test('状态变更被拒后显示原因，网络中断后重新读取实际状态', async t => {
  const inactive = { ...second, is_archived: true }
  let writes = 0
  const { form } = await setup(t, (_, { method }) => {
    if (method === 'PATCH') {
      if (++writes === 1) return Response.json({ is_default: ['请先取消归档'] }, { status: 400 })
      throw new Error('连接中断')
    }
    return Response.json(page([first, writes === 1 ? inactive : second]))
  })
  await form.changeStatus(second, 'default')
  assert.equal(form.actionError.value, '请先取消归档')
  assert.deepEqual(form.result.value.results, [first, inactive])
  await form.changeStatus(inactive, 'archive')
  assert.match(form.actionError.value, /核对/)
  assert.deepEqual(form.result.value.results, [first, second])
  assert.equal(writes, 2)
})

test('普通录入只显示未归档项，补记入口只显示归档项，均读取全部分页', async t => {
  const { default: Dropdown } = await server.ssrLoadModule('/src/components/shared/ChannelDropdown.vue')
  const requests = []
  t.mock.method(globalThis, 'fetch', async path => {
    const params = new URL(path, 'http://local').searchParams
    requests.push([params.get('include_archived'), params.get('page')])
    return Response.json(params.get('page') === '1'
      ? page([first], '/?page=2') : page([second, archived]))
  })
  for (const archivedOnly of [false, true]) {
    const html = await renderToString(h({
      ...Dropdown,
      async setup(props, ctx) {
        const state = Dropdown.setup(props, ctx)
        await state.load()
        return state
      },
    }, { archivedOnly }))
    assert.deepEqual(html.match(/<option value="\d+"/g), archivedOnly
      ? ['<option value="3"'] : ['<option value="1"', '<option value="2"'])
  }
  assert.deepEqual(requests, [['0', '1'], ['0', '2'], ['1', '1'], ['1', '2']])
})

test('交易筛选按名称列出全部渠道，保留历史选择，切换和清空时才更新条件', async t => {
  const { default: Dropdown } = await server.ssrLoadModule('/src/components/shared/ChannelDropdown.vue')
  t.mock.method(globalThis, 'fetch', async path => {
    const params = new URL(path, 'http://local').searchParams
    assert.equal(params.get('include_archived'), '1')
    return Response.json(params.get('page') === '1' ? page([first], '/?page=2') : page([archived]))
  })
  const changes = []
  let state
  const html = await renderToString(h({
    ...Dropdown,
    async setup(props, ctx) {
      state = Dropdown.setup(props, ctx)
      await state.load()
      return state
    },
  }, { filterMode: true, modelValue: 3, 'onUpdate:modelValue': id => changes.push(id) }))
  assert.match(html, /<option value=""[^>]*>全部渠道.*支付宝.*天天基金（已归档）/s)
  assert.deepEqual(changes, [])
  state.select(1)
  state.select(0)
  assert.deepEqual(changes, [1, null])
})

test('交易筛选仅在全部渠道加载成功后报告失效 ID，加载失败不清除条件', async t => {
  const { default: Dropdown } = await server.ssrLoadModule('/src/components/shared/ChannelDropdown.vue')
  let fail = true
  let invalid = 0
  t.mock.method(globalThis, 'fetch', async path => {
    if (path.includes('page=1')) return Response.json(page([first], '/?page=2'))
    if (fail) throw new Error('offline')
    return Response.json(page([archived]))
  })
  const html = await renderToString(h({
    ...Dropdown,
    async setup(props, ctx) {
      const state = Dropdown.setup(props, ctx)
      await state.load()
      assert.equal(invalid, 0)
      fail = false
      await state.load()
      return state
    },
  }, { filterMode: true, modelValue: 99, onInvalidFilter: () => invalid++ }))
  assert.equal(invalid, 1)
  assert.match(html, /全部渠道/)
  assert.doesNotMatch(html, /渠道不可用|value="99"/)
})

test('有引用的渠道只展示已使用，未引用的同名渠道需二次确认才发送删除请求', async t => {
  const used = { ...second, is_used: true }
  const calls = []
  const { form, html } = await setup(t, (url, { method, headers, body }) => {
    calls.push([method, url.pathname.split('/channels/')[1]])
    if (method === 'DELETE') {
      assert.equal(headers.get('X-CSRFToken'), 'test')
      assert.equal(body, undefined)
      return new Response(null, { status: 204 })
    }
    return Response.json(page([used]))
  }, page([used, archived]))
  const [, busy, free] = html.match(/<tr[^>]*>.*?<\/tr>/gs)
  assert.match(busy, /已使用/)
  assert.doesNotMatch(busy, /删除/)
  assert.match(free, /class="danger".*删除/s)
  await form.askDelete(used)
  await form.confirmDelete()
  assert.equal(form.deleting.value, null)
  await form.askDelete(archived)
  assert.equal(form.deleting.value.id, archived.id)
  assert.deepEqual(calls, [])
  await Promise.all([form.confirmDelete(), form.confirmDelete()])
  assert.deepEqual(calls, [['DELETE', '3/'], ['GET', '']])
  assert.match(form.notice.value, /已删除/)
  assert.deepEqual(form.result.value.results, [used])
})

test('删除原默认后跟随服务端顺延，末页删空退回上一页，重试仅重新读取', async t => {
  const calls = []
  const next = { ...second, is_default: true }
  const { form } = await setup(t, (url, { method }) => {
    if (method === 'DELETE') {
      calls.push(method)
      return new Response(null, { status: 204 })
    }
    calls.push(url.searchParams.get('page'))
    if (calls.length === 4) return new Response(null, { status: 503 })
    return Response.json(page([next]))
  }, page([first, second]))
  await form.askDelete(first)
  await form.confirmDelete()
  assert.deepEqual(form.result.value.results, [next])
  form.page.value = 3
  form.result.value = page([archived])
  await form.askDelete(archived)
  await form.confirmDelete()
  assert.match(form.notice.value, /已删除/)
  assert.match(form.loadError.value, /重试/)
  await form.load(form.page.value)
  assert.equal(form.page.value, 2)
  assert.deepEqual(calls, ['DELETE', '1', 'DELETE', '2', '2'])
})

test('确认前出现新引用时展示 409 原文，重新读取使用状态并禁止再次删除', async t => {
  const detail = '该渠道已有定投计划，只能归档'
  const calls = []
  const { form } = await setup(t, (_, { method }) => {
    calls.push(method)
    if (method === 'DELETE') return Response.json({ detail }, { status: 409 })
    return Response.json(page([{ ...first, is_used: true }]))
  }, page([first]))
  await form.askDelete(first)
  await form.confirmDelete()
  assert.equal(form.actionError.value, detail)
  assert.equal(form.notice.value, '')
  assert.equal(form.result.value.results[0].is_used, true)
  await form.askDelete(form.result.value.results[0])
  await form.confirmDelete()
  assert.deepEqual(calls, ['DELETE', 'GET'])
})

test('加载列表期间成功记账时丢弃已过期的可删除状态', async t => {
  const { ledgerRevision } = await server.ssrLoadModule('/src/stores/ledger.ts')
  let reads = 0
  const { form } = await setup(t, () => {
    if (++reads === 1) ledgerRevision.value++
    return Response.json(page([{ ...first, is_used: reads > 1 }]))
  })
  await form.load(1)
  assert.equal(reads, 2)
  assert.equal(form.result.value.results[0].is_used, true)
})
