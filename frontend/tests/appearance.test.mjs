import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { setImmediate as settle } from 'node:timers/promises'
import { runInNewContext } from 'node:vm'
import { effectScope, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { session } = await server.ssrLoadModule('/src/auth/session.ts')
const { preferences } = await server.ssrLoadModule('/src/stores/preferences.ts')
const { setupAppearance, useAppearance } = await server.ssrLoadModule('/src/composables/useAppearance.ts')
const { default: Card } = await server.ssrLoadModule('/src/components/settings/AppearanceCard.vue')
const defaults = { theme: 'system', green_up: false, price_sync_enabled: true, fx_sync_enabled: true }

function browser(t, { dark = false, saved = {}, cached, respond } = {}) {
  const media = Object.assign(new EventTarget(), { matches: dark })
  const root = {}
  const calls = []
  const storage = new Map()
  const accounts = new Map([[1, { ...defaults, ...saved }], [2, { ...defaults }]])
  globalThis.document = { documentElement: { dataset: root }, cookie: 'csrftoken=test' }
  globalThis.window = Object.assign(new EventTarget(), {
    matchMedia(query) {
      assert.equal(query, '(prefers-color-scheme: dark)')
      return media
    },
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
    },
  })
  t.mock.method(globalThis, 'fetch', async (path, { headers, method, body }) => {
    const id = Number(headers.get('X-User-Id'))
    const changes = body && JSON.parse(body)
    const call = { id, path, method, changes, csrf: headers.get('X-CSRFToken') }
    calls.push(call)
    const reply = respond?.(call, calls.length)
    if (reply) return reply
    if (changes) accounts.set(id, { ...accounts.get(id), ...changes })
    return Response.json(accounts.get(id))
  })
  session.user = { id: 1 }
  const key = preferences.value.cacheKey
  if (cached) storage.set(key, cached)
  const scope = effectScope()
  scope.run(setupAppearance)
  t.after(() => {
    scope.stop()
    session.user = null
    delete globalThis.document
    delete globalThis.window
  })
  return {
    ...useAppearance(), root, calls, key, storage, accounts,
    stop: () => scope.stop(),
    system(matches) {
      media.matches = matches
      media.dispatchEvent(new Event('change'))
    },
    otherTab(changedKey = key) {
      window.dispatchEvent(Object.assign(new Event('storage'), { key: changedKey }))
    },
  }
}

test('跟随本机系统，切换系统主题不修改服务器，卸载后解除监听', async t => {
  const { root, calls, system, stop } = browser(t)
  await settle()
  assert.deepEqual(root, { theme: 'light', greenUp: 'false' })
  const html = await renderToString(h(Card))
  assert.equal(html.match(/type="radio"/g).length, 3)
  assert.match(html, /value="system" checked/)
  assert.match(html, /role="switch" aria-label="绿涨红跌" aria-checked="false"/)
  system(true)
  assert.equal(root.theme, 'dark')
  stop()
  system(false)
  window.dispatchEvent(new Event('focus'))
  assert.equal(root.theme, 'dark')
  assert.deepEqual(calls.map(c => c.method), ['GET'])
})

test('立即预览并仅提交修改字段，新设备无缓存仍从服务端恢复账号外观', async t => {
  const { root, update, system, calls, storage, key } = browser(t)
  await settle()
  const saving = update({ theme: 'dark' })
  assert.equal(root.theme, 'dark')
  await saving
  await update({ green_up: true })
  assert.deepEqual(root, { theme: 'dark', greenUp: 'true' })
  assert.deepEqual(JSON.parse(storage.get(key)), { theme: 'dark', green_up: true })
  assert.deepEqual(calls.slice(1), [
    { id: 1, path: '/api/preferences/', method: 'PATCH', changes: { theme: 'dark' }, csrf: 'test' },
    { id: 1, path: '/api/preferences/', method: 'PATCH', changes: { green_up: true }, csrf: 'test' },
  ])
  session.user = null
  storage.clear()
  assert.deepEqual(root, { theme: 'light', greenUp: 'false' })
  session.user = { id: 1 }
  await settle()
  assert.deepEqual(root, { theme: 'dark', greenUp: 'true' })
  const html = await renderToString(h(Card))
  assert.match(html, /value="dark" checked/)
  assert.match(html, /aria-checked="true"/)
  await update({ theme: 'light' })
  system(true)
  assert.equal(root.theme, 'light')
  await update({ theme: 'system' })
  assert.equal(root.theme, 'dark')
})

test('同账号缓存只作预览，跨标签页和跨设备以服务器为准，刷新不回写', async t => {
  const { root, otherTab, calls, accounts } = browser(t, {
    cached: '{"theme":"dark","green_up":true}', saved: { theme: 'light' },
  })
  assert.deepEqual(root, { theme: 'dark', greenUp: 'true' })
  await settle()
  assert.deepEqual(root, { theme: 'light', greenUp: 'false' })
  accounts.set(1, { ...defaults, theme: 'dark' })
  otherTab('another-key')
  assert.equal(calls.length, 1)
  otherTab()
  await settle()
  assert.equal(root.theme, 'dark')
  accounts.set(1, { ...defaults, green_up: true })
  window.dispatchEvent(new Event('focus'))
  await settle()
  assert.deepEqual(root, { theme: 'light', greenUp: 'true' })
  assert.deepEqual(calls.map(c => c.method), ['GET', 'GET', 'GET'])
})

test('损坏或禁用本地存储仍能读取和保存账号偏好', async t => {
  const { root, accounts, update } = browser(t, { cached: '{', dark: true })
  assert.equal(root.theme, 'dark')
  Object.defineProperty(window, 'localStorage', { get() { throw new Error('blocked') } })
  await settle()
  await update({ theme: 'light' })
  await update({ green_up: true })
  assert.deepEqual(root, { theme: 'light', greenUp: 'true' })
  assert.deepEqual(accounts.get(1), { ...defaults, theme: 'light', green_up: true })
  assert.doesNotMatch(await renderToString(h(Card)), /无法保存|加载失败/)
})

test('旧账号的迟到响应和缓存不能覆盖新账号及退出后的外观', async t => {
  const old = Promise.withResolvers()
  const { root, key, storage, calls } = browser(t, {
    cached: '{"theme":"dark","green_up":true}',
    respond: ({ id }) => id === 1 && old.promise,
  })
  assert.equal(root.theme, 'dark')
  session.user = { id: 2 }
  assert.deepEqual(root, { theme: 'light', greenUp: 'false' })
  await settle()
  old.resolve(Response.json({ ...defaults, theme: 'dark' }))
  await settle()
  assert.deepEqual(root, { theme: 'light', greenUp: 'false' })
  assert.equal(JSON.parse(storage.get(key)).green_up, true)
  assert.deepEqual(calls.map(c => c.id), [1, 2])
  session.user = null
  assert.deepEqual(root, { theme: 'light', greenUp: 'false' })
})

test('后台读取迟于新的外观写入返回，保留最新结果', async t => {
  const slow = Promise.withResolvers()
  const { root, update, calls } = browser(t, { respond: (_, n) => n === 2 && slow.promise })
  await settle()
  window.dispatchEvent(new Event('focus'))
  await update({ theme: 'dark' })
  slow.resolve(Response.json(defaults))
  await settle()
  assert.equal(root.theme, 'dark')
  assert.deepEqual(calls.map(c => c.method), ['GET', 'GET', 'PATCH'])
})

test('保存失败先撤回本地预览并只读回一次，不重发写操作', async t => {
  const { update, root, calls, error, storage, key } = browser(t, {
    respond: ({ method }) => method === 'PATCH' && new Response(null, { status: 503 }),
  })
  await settle()
  await update({ theme: 'dark' })
  assert.match(error.value, /核对当前选择/)
  assert.equal(root.theme, 'light')
  assert.equal(JSON.parse(storage.get(key)).theme, 'system')
  assert.deepEqual(calls.map(c => c.method), ['GET', 'PATCH', 'GET'])
})

test('偏好读取失败时不可覆盖服务器，重试成功后才能修改', async t => {
  const { update, ready, calls } = browser(t, {
    respond: (_, n) => n === 1 && new Response(null, { status: 503 }),
  })
  await settle()
  assert.match(await renderToString(h(Card)), /外观偏好加载失败/)
  assert.equal(ready.value, false)
  await update({ theme: 'dark' })
  assert.equal(calls.length, 1)
  await preferences.value.refresh()
  assert.equal(ready.value, true)
  await update({ theme: 'dark' })
  assert.deepEqual(calls.map(c => c.method), ['GET', 'GET', 'PATCH'])
})

test('首屏只采用当前会话的缓存，未登录、缓存损坏或禁用时跟随系统', () => {
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8')
  assert.match(html, /data-session-user=""/)
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1]
  function paint(sessionUser, keyValue, dark = false) {
    const dataset = { sessionUser }
    const read = []
    runInNewContext(script, {
      document: { documentElement: { dataset } },
      window: {
        matchMedia: () => ({ matches: dark }),
        localStorage: { getItem(key) {
          read.push(key)
          if (keyValue instanceof Error) throw keyValue
          return keyValue
        } },
      },
    })
    assert.deepEqual(read, sessionUser ? ['fund-pooling:preferences:' + sessionUser] : [])
    return dataset.theme
  }

  assert.equal(paint('', '{"theme":"dark"}'), 'light')
  assert.equal(paint('17', '{"theme":"dark"}'), 'dark')
  assert.equal(paint('19', '{"theme":"light"}', true), 'light')
  assert.equal(paint('17', '{', true), 'dark')
  assert.equal(paint('19', new Error('blocked')), 'light')
})

test('等待账号确认时保持入口主题，确认退出后立即跟随系统', t => {
  session.loaded = false
  session.user = null
  const root = { sessionUser: '42', theme: 'dark' }
  globalThis.document = { documentElement: { dataset: root } }
  globalThis.window = Object.assign(new EventTarget(), {
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
  })
  const scope = effectScope()
  t.after(() => {
    scope.stop()
    session.loaded = false
    delete globalThis.document
    delete globalThis.window
  })
  scope.run(setupAppearance)
  assert.equal(root.theme, 'dark')
  session.loaded = true
  assert.equal(root.theme, 'light')
})

test('不同标签页在读取途中确认修改时，迟到的旧值不能写回缓存', async t => {
  const slow = Promise.withResolvers()
  const { root, storage, key, otherTab, calls } = browser(t, {
    saved: { theme: 'dark' }, respond: (_, n) => n === 1 && slow.promise,
  })
  otherTab()
  await settle()
  assert.equal(root.theme, 'dark')
  slow.resolve(Response.json(defaults))
  await settle()
  assert.equal(root.theme, 'dark')
  assert.equal(JSON.parse(storage.get(key)).theme, 'dark')
  assert.deepEqual(calls.map(c => c.method), ['GET', 'GET'])
})

test('不完整的返回值不会静默关闭开关或覆盖已确认的偏好', async t => {
  const { ready, root, update, calls } = browser(t, {
    respond: (_, n) => (n === 1 || n === 3) && Response.json({ theme: 'dark' }),
  })
  await settle()
  assert.equal(ready.value, false)
  await preferences.value.refresh()
  assert.equal(ready.value, true)
  await update({ theme: 'dark' })
  assert.equal(root.theme, 'light')
  assert.deepEqual(preferences.value.value, defaults)
  assert.deepEqual(calls.map(c => c.method), ['GET', 'GET', 'PATCH', 'GET'])
})
