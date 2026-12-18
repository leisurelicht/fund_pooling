import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate } from 'node:timers/promises'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer({ userId: 1 })
const { default: ChannelManager } = await server.ssrLoadModule('/src/components/settings/ChannelManager.vue')
const first = { id: 1, preset_id: null, preset_name: null, alias: '', name: '支付宝', type: 'third_party', is_default: true, is_archived: false, is_used: false }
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
  assert.match(html, /添加渠道.*渠道列表.*支付宝.*第三方平台.*class="badge".*默认.*使用中.*天天基金.*class="archived".*天天基金.*已归档/s)
  assert.equal(html.match(/class="badge"/g).length, 1)
  assert.match(html, /上一页.*下一页/s)
  assert.match(html, /第三方平台.*银行.*券商.*直销/s)
})

test('切换账号后渠道列表、预置目录和选择器都提示刷新页面', async t => {
  const detail = '登录账号已变化，请刷新页面'
  const { form } = await setup(t, () => Response.json({ detail }, { status: 403 }))
  await form.load(1)
  assert.equal(form.loadError.value, detail)

  const { default: Picker } = await server.ssrLoadModule('/src/components/settings/ChannelPresetPicker.vue')
  const { default: Dropdown } = await server.ssrLoadModule('/src/components/shared/ChannelDropdown.vue')
  for (const [component, props] of [[Picker, { selected: null, busy: false }], [Dropdown, {}]]) {
    const html = await renderToString(h({
      ...component,
      async setup(props, context) {
        const state = component.setup(props, context)
        await state.load()
        return state
      },
    }, props))
    assert.ok(html.includes(detail))
  }
})

test('渠道写入被拒绝后清除旧列表，不自动重发或读取新账本', async t => {
  const detail = '登录账号已变化，请刷新页面'
  const calls = []
  const { form } = await setup(t, (_, { method }) => {
    calls.push(method)
    return Response.json({ detail }, { status: 403 })
  }, page([first, second]))
  form.name.value = '新渠道'
  await form.save()
  assert.equal(form.formError.value, detail)
  assert.equal(form.result.value, null)
  await form.changeStatus(second, 'default')
  await form.askDelete(second)
  await form.confirmDelete()
  assert.equal(form.loadError.value, detail)
  assert.equal(form.deleting.value, null)
  assert.equal(form.busy.value, false)
  assert.deepEqual(calls, ['POST', 'PATCH', 'DELETE'])
})

test('新建只发送有效的名称和类型，重复提交只写一次，再按服务端结果显示默认渠道', async t => {
  const rows = []
  const { form } = await setup(t, (url, { method, headers, body }) => {
    assert.match(url.pathname, /\/channels\/$/)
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
    await form.open()
    form.switchSource('private')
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

test('默认与归档操作互斥，已归档只能编辑或取消归档', async t => {
  const { html } = await setup(t, null, page([first, second, archived]))
  const [a, b, c] = html.match(/<tr[^>]*>.*?<\/tr>/gs).slice(1)
  assert.match(a, /编辑.*归档/s)
  assert.doesNotMatch(a, /设为默认|取消归档/)
  assert.match(b, /编辑.*设为默认.*归档/s)
  assert.match(c, /编辑.*取消归档/s)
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

test('渠道接口独立挂载并保留筛选参数', async t => {
  const api = await server.ssrLoadModule('/src/api/channels.ts')
  const base = (server.config.env.VITE_API_BASE ?? '/api').replace(/\/$/, '')
  const calls = []
  await setup(t, (url, options) => {
    calls.push([options.method ?? 'GET', url.pathname + url.search])
    return Response.json({ id: 42 })
  })
  await api.fetchChannelPresets()
  await api.fetchUserChannels({ include_archived: '0' })
  await api.createUserChannel({ name: '银行', type: 'bank' })
  await api.updateUserChannel(42, { is_default: true })
  await api.deleteUserChannel(42)
  assert.deepEqual(calls, [
    ['GET', base + '/channels/presets/'],
    ['GET', base + '/channels/?include_archived=0'],
    ['POST', base + '/channels/'],
    ['PATCH', base + '/channels/42/'],
    ['DELETE', base + '/channels/42/'],
  ])
})

const preset = { id: 87, name: '招商银行', type: 'bank', user_channel_id: null, is_archived: false }
const subscription = {
  ...first, id: 21, preset_id: preset.id, preset_name: preset.name, type: 'bank',
  name: '工资卡', alias: '工资卡',
}

test('添加预置平台后按个人渠道 ID 编辑和清空别名，不发送共享名称或类型', async t => {
  const calls = []
  let current = subscription
  const { form, html } = await setup(t, (url, { method, body }) => {
    if (method === 'GET') return Response.json(page([current]))
    const payload = JSON.parse(body)
    calls.push([url.pathname.split('/channels/')[1], method, payload])
    current = { ...subscription, alias: payload.alias, name: payload.alias || preset.name }
    return Response.json(current)
  }, page([subscription, second]))
  assert.match(html, /工资卡.*预置 · 招商银行.*别名.*私有渠道/s)
  await form.open()
  assert.equal(form.source.value, 'preset')
  await form.save()
  assert.equal(calls.length, 0)
  form.selectPreset(preset)
  form.name.value = ' 工资卡 '
  await Promise.all([form.save(), form.save()])
  assert.equal(form.savedId.value, 21)
  await form.open(current)
  assert.equal(form.name.value, '工资卡')
  form.name.value = '   '
  await form.save()
  assert.equal(form.result.value.results[0].name, '招商银行')
  assert.deepEqual(calls, [
    ['', 'POST', { preset_id: 87, alias: '工资卡' }],
    ['21/', 'PATCH', { alias: '' }],
  ])
})

test('目录中已添加项不可重复提交，恢复归档只更新旧绑定的状态', async t => {
  const calls = []
  const { form } = await setup(t, (url, { method, body }) => {
    if (method === 'GET') return Response.json(page([subscription]))
    calls.push([url.pathname.split('/channels/')[1], method, JSON.parse(body)])
    return Response.json(subscription)
  })
  await form.open()
  form.selectPreset({ ...preset, user_channel_id: 21 })
  await form.save()
  assert.equal(calls.length, 0)
  form.selectPreset(null)
  form.selectPreset({ ...preset, user_channel_id: 21, is_archived: true })
  assert.equal(form.submitText.value, '恢复渠道')
  await form.save()
  assert.match(form.notice.value, /已恢复.*工资卡/)
  assert.deepEqual(calls, [['21/', 'PATCH', { is_archived: false }]])
})

test('目录冲突会重读个人列表并清空选择，切换私有模式不会泄露上一次选择', async t => {
  const calls = []
  const { form } = await setup(t, (_, { method, body }) => {
    if (method === 'GET') return Response.json(page([subscription]))
    calls.push(JSON.parse(body))
    if (calls.length === 1) return Response.json({ detail: '已添加该预置渠道' }, { status: 409 })
    return Response.json(first)
  })
  await form.open()
  form.selectPreset(preset)
  await form.save()
  await setImmediate()
  assert.equal(form.formError.value, '已添加该预置渠道')
  assert.equal(form.selected.value, null)
  assert.equal(form.result.value.results[0].id, 21)
  form.selectPreset(preset)
  form.name.value = '旧别名'
  form.switchSource('private')
  assert.equal(form.name.value, '')
  assert.equal(form.selected.value, null)
  form.name.value = '备用账户'
  form.type.value = 'direct'
  await form.save()
  assert.deepEqual(calls, [{ preset_id: 87 }, { name: '备用账户', type: 'direct' }])
})

test('预置列表按名称和类别搜索，已添加、可恢复的渠道有明确标记', async t => {
  const { default: Picker } = await server.ssrLoadModule('/src/components/settings/ChannelPresetPicker.vue')
  const rows = [preset, { ...preset, id: 88, user_channel_id: 7, name: '甲银行' },
    { ...preset, id: 89, user_channel_id: 8, name: '天天基金', type: 'third_party', is_archived: true }]
  let state
  let attempts = 0
  const changes = []
  t.mock.method(globalThis, 'fetch', async url => {
    assert.match(url, /\/channels\/presets\/$/)
    if (++attempts === 1) throw new Error('offline')
    return Response.json(rows)
  })
  const html = await renderToString(h({
    ...Picker,
    async setup(props, ctx) {
      state = Picker.setup(props, ctx)
      await state.load()
      assert.match(state.error.value, /加载失败/)
      await state.load()
      return state
    },
  }, { selected: preset, busy: false, onSelect: row => changes.push(row) }))
  assert.match(html, /天天基金.*已归档.*招商银行.*disabled.*甲银行.*已添加/s)
  state.search('招商')
  assert.deepEqual(state.groups.value.flatMap(g => g.items.map(i => i.id)), [87])
  state.search('第三方')
  assert.deepEqual(state.groups.value.flatMap(g => g.items.map(i => i.id)), [89])
  assert.deepEqual(changes, [null])
})

test('没有可选渠道时用提示替代录入下拉框，交易筛选仍保留全部渠道', async t => {
  const { default: Dropdown } = await server.ssrLoadModule('/src/components/shared/ChannelDropdown.vue')
  t.mock.method(globalThis, 'fetch', async () => Response.json(page([])))
  const render = props => renderToString(h({
    ...Dropdown,
    async setup(props, ctx) {
      const state = Dropdown.setup(props, ctx)
      await state.load()
      return state
    },
  }, { inputId: 're-channel', ...props }))
  const empty = await render({})
  assert.match(empty, /<output[^>]*id="re-channel"[^>]*>.*渠道管理.*添加渠道/s)
  assert.doesNotMatch(empty, /<select|选择渠道/)
  const archived = await render({ archivedOnly: true })
  assert.match(archived, /暂无已归档渠道/)
  assert.doesNotMatch(archived, /<select|添加渠道/)
  assert.match(await render({ filterMode: true }), /<select.*全部渠道/s)
})

test('私有与预置同名时下拉选项仍能识别两条个人记录', async t => {
  const { default: Dropdown } = await server.ssrLoadModule('/src/components/shared/ChannelDropdown.vue')
  t.mock.method(globalThis, 'fetch', async () =>
    Response.json(page([subscription, { ...second, name: subscription.name }])))
  const html = await renderToString(h({
    ...Dropdown,
    async setup(props, ctx) {
      const state = Dropdown.setup(props, ctx)
      await state.load()
      return state
    },
  }))
  assert.match(html, /value="21".*工资卡（预置 #21）.*value="2".*工资卡（私有 #2）/s)
  assert.doesNotMatch(html, /value="87"/)
})

test('旧私有渠道可补全缺失类型，编辑时保留个人 ID', async t => {
  let change
  const prior = { ...second, type: '' }
  const { form, html } = await setup(t, (_, { method, body }) => {
    if (method === 'GET') return Response.json(page([second]))
    change = JSON.parse(body)
    return Response.json(second)
  }, page([prior]))
  assert.match(html, /未分类/)
  await form.open(prior)
  assert.equal(form.canSave.value, false)
  form.type.value = 'third_party'
  await form.save()
  assert.deepEqual(change, { name: second.name, type: 'third_party' })
  assert.equal(form.savedId.value, prior.id)
})
