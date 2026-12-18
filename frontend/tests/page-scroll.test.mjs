import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate as settle } from 'node:timers/promises'
import { createRenderer, h, nextTick, ssrContextKey } from 'vue'
import { createMemoryHistory, RouterView } from 'vue-router'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const base = (server.config.env.VITE_API_BASE ?? '/api').replace(/\/$/, '')
const { createAppRouter } = await server.ssrLoadModule('/src/router/index.ts')
const { session } = await server.ssrLoadModule('/src/auth/session.ts')
const renderer = createRenderer({
  createElement: () => ({}), createComment: () => ({}),
  insert() {}, remove() {}, parentNode() {}, nextSibling() {},
})

// 在无 DOM 环境保留真实的页面 setup、模板引用、加载请求与挂载顺序。
async function component(file, children = {}) {
  const { default: view } = await server.ssrLoadModule('/src/' + file + '.vue')
  return { setup(props, context) {
    view.setup(props, context)
    return () => h('section', Object.entries(children).map(([ref, child]) => h(child, { ref })))
  } }
}
const sips = await component('views/SipsView')
const settings = await component('views/SettingsView', {
  channels: await component('components/settings/ChannelManager'),
  sources: await component('components/settings/DataSourceCard', {
    rates: await component('components/settings/FxRateManager'),
  }),
})

async function mount(t) {
  session.user = { id: 1 }
  session.loaded = true
  globalThis.window = Object.assign(new EventTarget(), { scrollX: 0, scrollY: 0, scrollTo(_, top) { this.scrollY = top } })
  const requests = new Map()
  t.mock.method(globalThis, 'fetch', async input => {
    assert.ok(input.startsWith(base + '/'))
    const endpoint = input.slice(base.length + 1).split('?')[0].replace(/\/$/, '')
    const deferred = requests.get(endpoint)
    if (deferred) await deferred.promise
    if (endpoint === 'sips/create-requests') return Response.json([])
    return Response.json({ count: 10, results: [] })
  })
  const router = createAppRouter(createMemoryHistory())
  router.addRoute({ path: '/sips', name: 'sips', component: sips })
  router.addRoute({ path: '/settings', name: 'settings', component: settings })
  await router.push('/sips')
  const app = renderer.createApp(RouterView).provide(ssrContextKey, {}).use(router)
  t.after(() => {
    app.unmount()
    delete globalThis.window
    session.user = null
    session.loaded = false
  })
  app.mount({})
  await settle()
  window.scrollY = 380
  await router.push({ path: '/settings', state: { position: 3 } })
  window.scrollY = 0
  await settle()
  return {
    router,
    async navigate(delta, ...hold) {
      for (const endpoint of hold) requests.set(endpoint, Promise.withResolvers())
      const from = router.currentRoute.value
      router.go(delta)
      await settle()
      const to = router.currentRoute.value
      assert.equal(to.name, delta > 0 ? 'settings' : 'sips')
      // 内存历史不触发浏览器滚动回调，按两页离开时的坐标调用生产配置。
      const saved = { left: 0, top: delta > 0 ? 310 : 380 }
      assert.equal(router.options.scrollBehavior(to, from, saved), false)
      await nextTick()
    },
    async release(endpoint) {
      requests.get(endpoint).resolve()
      requests.delete(endpoint)
      await settle()
    },
  }
}

test('定投后退等待计划，设置前进等待渠道、数据源和汇率，最后一个请求完成后才恢复', async t => {
  const { navigate, release } = await mount(t)
  window.scrollY = 310
  for (const last of ['channels', 'quote-sync/status', 'market-data/fx-rates']) {
    await navigate(-1, 'sips')
    assert.equal(window.scrollY, 0)
    await release('sips')
    assert.equal(window.scrollY, 380)
    await navigate(1, last)
    assert.equal(window.scrollY, 0)
    await release(last)
    assert.equal(window.scrollY, 310)
  }
})

test('加载中手动滚动后回到顶部，或在滚动事件派发前完成加载，都不抢回位置', async t => {
  const { navigate, release } = await mount(t)
  await navigate(-1, 'sips')
  window.scrollY = 67
  window.dispatchEvent(new Event('scroll'))
  window.scrollY = 0
  await release('sips')
  assert.equal(window.scrollY, 0)
  await navigate(1, 'channels')
  window.scrollY = 120
  await release('channels')
  assert.equal(window.scrollY, 120)
})

test('离开定投或在设置页改查询参数后，迟到的响应不能重新定位', async t => {
  const { navigate, release, router } = await mount(t)
  await navigate(-1, 'sips')
  await navigate(1, 'market-data/fx-rates')
  await release('sips')
  assert.equal(window.scrollY, 0)
  await router.replace({ query: { source: 'fixture' } })
  await release('market-data/fx-rates')
  assert.equal(window.scrollY, 0)
})

test('换账号时，旧账号的历史位置和加载中的定位均失效', async t => {
  const { navigate, release } = await mount(t)
  await navigate(-1, 'sips')
  session.user = { id: 2 }
  await release('sips')
  assert.equal(window.scrollY, 0)
  await navigate(1, 'quote-sync/status')
  await release('quote-sync/status')
  assert.equal(window.scrollY, 0)
})

async function backToSettings(router, top) {
  const from = router.currentRoute.value
  router.back()
  await settle()
  const to = router.currentRoute.value
  assert.equal(to.name, 'settings')
  assert.equal(router.options.scrollBehavior(to, from, { left: 0, top }), false)
  await nextTick()
}

test('设置页打开补记回执的重算并取消，新历史条目仍可从定投返回原位置', async t => {
  const { router } = await mount(t)
  window.scrollY = 345
  await router.push({ name: 'settings', query: { from_date: '2026-11-01', to_date: '2026-11-12' } })
  await router.replace({ query: { from_date: undefined, to_date: undefined } })
  assert.equal(router.currentRoute.value.fullPath, '/settings')
  assert.equal(window.scrollY, 345)
  window.scrollY = 512
  await router.push('/sips')
  await backToSettings(router, 512)
  assert.equal(window.scrollY, 512)
  // 同地址的上一条设置历史也应独立恢复。
  await backToSettings(router, 345)
  assert.equal(window.scrollY, 345)
})

test('连续回退到前一账号的设置历史时，每个同名路由都检查账户归属', async t => {
  const { router } = await mount(t)
  await router.push('/settings?source=fixture')
  await router.push('/settings')
  await router.push('/sips')
  session.user = { id: 2 }
  await backToSettings(router, 512)
  assert.equal(window.scrollY, 0)
  window.scrollY = 77
  await backToSettings(router, 345)
  assert.equal(router.currentRoute.value.fullPath, '/settings?source=fixture')
  assert.equal(window.scrollY, 0)
})

test('历史记录归属新账号时一并清理浏览器留给原生刷新的旧账号坐标', async t => {
  const { router } = await mount(t)
  const { history } = router.options
  await router.push({ name: 'settings', query: { source: 'fixture' }, state: {
    position: 4, scrollOwner: 1, scrollEntry: 'first', scroll: { left: 0, top: 524 },
  } })
  assert.equal(history.state.scroll.top, 524)
  window.scrollY = 524
  await router.push('/sips')
  session.user = { id: 2 }
  await backToSettings(router, 524)
  assert.equal(window.scrollY, 0)
  assert.equal(history.state.scrollOwner, 2)
  assert.notEqual(history.state.scrollEntry, 'first')
  assert.equal(history.state.scroll, null)
})

for (const [user, oldTop, newTop] of [[1, 371, 126], [1, 239, 0], [2, 633, 287]]) {
  test(`覆盖前进分支后，账号 ${user} 的新位置 ${newTop} 不继承旧分支的 ${oldTop}`, async t => {
    const { router } = await mount(t)
    const { history } = router.options
    const oldEntry = history.state.scrollEntry
    window.scrollY = oldTop
    router.back()
    await settle()
    session.user = { id: user }
    await router.push({ path: '/settings', state: { position: 3 } })
    assert.equal(history.state.scrollOwner, user)
    assert.notEqual(history.state.scrollEntry, oldEntry)
    window.scrollY = newTop
    await router.push('/sips')
    // 浏览器历史的 position 和 fullPath 相同，Vue Router 会先给出被覆盖分支的坐标。
    await backToSettings(router, oldTop)
    assert.equal(window.scrollY, newTop)
    // 再前进、后退时，以本条目最后离开的位置为准。
    for (const next of [270, 183, 0, 135]) {
      window.scrollY = next
      router.forward()
      await settle()
      await backToSettings(router, newTop)
      assert.equal(window.scrollY, next)
    }
  })
}
