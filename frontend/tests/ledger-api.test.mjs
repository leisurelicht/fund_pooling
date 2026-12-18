import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate as settle } from 'node:timers/promises'
import { effectScope } from 'vue'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { session, loadSession, login, logout, setupSessionChecks } = await server.ssrLoadModule('/src/auth/session.ts')
const channels = await server.ssrLoadModule('/src/api/channels.ts')
const market = await server.ssrLoadModule('/src/api/marketData.ts')
const auth = await server.ssrLoadModule('/src/api/auth.ts')

const mismatch = { code: 'session_user_changed', detail: '登录账号已变化，请刷新页面' }

function openBook(t, id) {
  session.user = { id }
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => {
    session.user = null
    session.loaded = session.changed = false
    delete globalThis.document
  })
}

test('渠道目录、列表和写操作按页面账号发送，重新登录后使用新账号', async t => {
  openBook(t, 7)
  const calls = []
  t.mock.method(globalThis, 'fetch', async (_, { method, headers }) => {
    calls.push([method, headers.get('X-User-Id'), headers.get('X-CSRFToken')])
    return method === 'DELETE' ? new Response(null, { status: 204 }) : Response.json({})
  })
  await channels.fetchChannelPresets()
  await channels.fetchUserChannels()
  await channels.createUserChannel({ preset_id: 3 })
  await channels.updateUserChannel(42, { is_default: true })
  await channels.deleteUserChannel(42)
  session.user = { id: 8 }
  await channels.fetchUserChannels()
  assert.deepEqual(calls, [
    ['GET', '7', null], ['GET', '7', null], ['POST', '7', 'test'],
    ['PATCH', '7', 'test'], ['DELETE', '7', 'test'], ['GET', '8', null],
  ])
})

test('补取 CSRF 期间切换账号，原渠道请求仍携带发起时的账号并传递 403', async t => {
  openBook(t, 7)
  document.cookie = ''
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    const headers = new Headers(init.headers)
    if (url.endsWith('/auth/csrf/')) {
      assert.equal(headers.has('X-User-Id'), false)
      session.user = { id: 8 }
      document.cookie = 'csrftoken=rotated'
      return Response.json({})
    }
    assert.equal(headers.get('X-User-Id'), '7')
    assert.equal(headers.get('X-CSRFToken'), 'rotated')
    return Response.json({ detail: '登录账号已变化，请刷新页面' }, { status: 403 })
  })
  await assert.rejects(channels.createUserChannel({ name: '银行', type: 'bank' }), {
    status: 403, message: '登录账号已变化，请刷新页面',
  })
})

test('显式指定的原账本优先于当前会话，旧请求被拒绝不清除新账号', async t => {
  openBook(t, 8)
  const preferences = await server.ssrLoadModule('/src/api/preferences.ts')
  const sync = await server.ssrLoadModule('/src/api/quoteSync.ts')
  const analytics = await server.ssrLoadModule('/src/api/analytics.ts')
  const data = await server.ssrLoadModule('/src/api/dataManagement.ts')
  const transactions = await server.ssrLoadModule('/src/api/transactions.ts')
  t.mock.method(globalThis, 'fetch', async (_, init) => {
    assert.equal('ownerId' in init, false)
    assert.equal(init.headers.get('X-User-Id'), '7')
    return Response.json(mismatch, { status: 403 })
  })
  for (const call of [
    () => preferences.fetchPreferences(7),
    () => preferences.updatePreferences(7, { theme: 'light' }),
    () => sync.fetchSyncStatus(7),
    () => sync.syncQuotes(7),
    () => analytics.fetchPerformance('all', 7),
    () => data.fetchDataStats(7),
    () => data.clearData({ confirm_text: '确认删除', user_id: 7 }),
    () => transactions.exportTransactions(7),
  ]) await assert.rejects(call(), { status: 403 })
  assert.equal(session.user.id, 8)
  assert.equal(session.changed, false)
})

test('读取已知账号、共享行情及退出都固定页面账号，公开配置无需编号', async t => {
  openBook(t, 7)
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    const publicCall = url.endsWith('/auth/config/')
    assert.equal(init.headers.get('X-User-Id'), publicCall ? null : '7')
    if (!publicCall) assert.equal(init.cache, 'no-store')
    if (init.method !== 'GET') assert.equal(init.headers.get('X-CSRFToken'), 'test')
    return Response.json({ user: { id: 7 } })
  })
  await auth.fetchAuthConfig()
  await auth.fetchMe()
  await market.searchAssets('ABC')
  await market.createAsset({ code: 'ABC' })
  await market.fetchAssetPrices('ABC', { kind: 'nav' })
  await market.fetchAssetPriceList('ABC', {})
  await market.createAssetPrice('ABC', { kind: 'nav' })
  await market.deleteAssetPrice('A/B', { date: '2026-05-12', kind: 'nav' })
  await market.fetchFxRates()
  await market.createFxRate({ base: 'USD' })
  await market.deleteFxRate({ date: '2026-05-12', base: 'USD', quote: 'CNY' })
  await logout()
  assert.equal(session.user, null)
})

test('没有账号时仅首次识别会话允许不带编号，业务读写在发送前停止', async t => {
  t.after(() => { session.loaded = false })
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push([url, init.headers.get('X-User-Id')])
    return Response.json({ user: { id: 7 } })
  })
  await assert.rejects(channels.fetchUserChannels(), { status: 403 })
  await assert.rejects(channels.createUserChannel({ preset_id: 9 }), { status: 403 })
  await assert.rejects(market.fetchFxRates(), { status: 403 })
  await auth.fetchMe()
  session.loaded = true
  await assert.rejects(auth.fetchMe(), { status: 403 })
  await loadSession(true)
  assert.equal(session.user, null)
  assert.deepEqual(calls, [['/api/auth/me/', null]])
})

test('旧请求在本页重新登录后才成功或被拒，均不能带回旧数据或锁住新账号', async t => {
  openBook(t, 7)
  t.mock.method(globalThis, 'fetch', async (_, { headers }) => {
    const id = Number(headers.get('X-User-Id'))
    session.user = { id: id + 1 }
    return id === 7
      ? Response.json({ results: [{ name: '旧账号私有渠道' }] })
      : Response.json(mismatch, { status: 403 })
  })
  for (const id of [8, 9]) {
    await assert.rejects(channels.fetchUserChannels(), { status: 403 })
    assert.equal(session.user.id, id)
    assert.equal(session.changed, false)
  }
})

test('首次加载沿用服务端页面编号，账号已变时不会自动切到新账号或再发请求', async t => {
  openBook(t, 7)
  session.user = null
  document.documentElement = { dataset: { sessionUser: '7' } }
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, { headers }) => {
    calls.push([url, headers.get('X-User-Id')])
    return Response.json(mismatch, { status: 403 })
  })
  await loadSession()
  assert.equal(session.changed, true)
  assert.equal(session.user, null)
  await loadSession(true)
  await assert.rejects(channels.fetchUserChannels(), { status: 403 })
  assert.deepEqual(calls, [['/api/auth/me/', '7']])
})

test('账号冲突停止旧页面和后续写入，普通权限拒绝仍可重试', async t => {
  openBook(t, 7)
  const calls = []
  t.mock.method(globalThis, 'fetch', async url => {
    calls.push(url)
    return Response.json(calls.length === 1 ? { detail: 'CSRF 校验失败' } : mismatch, { status: 403 })
  })
  await assert.rejects(channels.fetchUserChannels(), { status: 403 })
  assert.equal(session.user.id, 7)
  await assert.rejects(logout(), { status: 403 })
  assert.equal(session.changed, true)
  assert.equal(session.user, null)
  await assert.rejects(channels.createUserChannel({ preset_id: 1 }), { status: 403 })
  assert.deepEqual(calls, ['/api/channels/', '/api/auth/logout/'])
})

test('标签页间只通知登录状态变化，收到通知后按本页编号复核，不采用消息里的账号', async t => {
  openBook(t, 7)
  const sent = []
  let channel
  globalThis.window = Object.assign(new EventTarget(), {
    BroadcastChannel: class {
      constructor() { channel = this }
      postMessage(data) { sent.push(data) }
      close() { channel = null }
    },
  })
  const scope = effectScope()
  t.after(() => {
    scope.stop()
    delete globalThis.window
  })
  scope.run(setupSessionChecks)
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, { headers }) => {
    calls.push([url, headers.get('X-User-Id')])
    if (url.endsWith('/logout/')) return new Response(null, { status: 204 })
    if (url.endsWith('/login/')) return Response.json({ user: { id: 8 } })
    return calls.length === 3 ? Response.json({ user: { id: 8 } }) : Response.json(mismatch, { status: 403 })
  })
  await logout()
  channel.onmessage({ data: { id: 9 } })
  await login('new', 'test')
  assert.deepEqual(sent, [null, null])
  const owner = session.user
  channel.onmessage({ data: { id: 9 } })
  await settle()
  assert.equal(session.user, owner)
  channel.onmessage({ data: null })
  await settle()
  assert.equal(session.user, null)
  assert.equal(session.changed, true)
  assert.deepEqual(calls, [
    ['/api/auth/logout/', '7'], ['/api/auth/login/', null],
    ['/api/auth/me/', '8'], ['/api/auth/me/', '8'],
  ])
  scope.stop()
  assert.equal(channel, null)
})

test('浏览器禁用标签页通知时，从往返缓存恢复仍按原账号核对，网络错误不清除页面', async t => {
  openBook(t, 7)
  globalThis.window = Object.assign(new EventTarget(), {
    BroadcastChannel: class { constructor() { throw new Error('disabled') } },
  })
  const scope = effectScope()
  t.after(() => {
    scope.stop()
    delete globalThis.window
  })
  scope.run(setupSessionChecks)
  let calls = 0
  t.mock.method(globalThis, 'fetch', async (url, { headers }) => {
    assert.equal(url, '/api/auth/me/')
    assert.equal(headers.get('X-User-Id'), '7')
    if (++calls === 1) throw new TypeError('offline')
    return Response.json(mismatch, { status: 403 })
  })
  function restore() {
    window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true }))
    return settle()
  }
  window.dispatchEvent(new Event('pageshow'))
  assert.equal(calls, 0)
  await restore()
  assert.equal(session.user.id, 7)
  await restore()
  assert.equal(session.changed, true)
  assert.equal(calls, 2)
})
