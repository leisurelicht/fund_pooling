import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate as settle } from 'node:timers/promises'
import { createRenderer, h, markRaw, nextTick, ref, ssrContextKey } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { session } = await server.ssrLoadModule('/src/auth/session.ts')
const { usePositions } = await server.ssrLoadModule('/src/composables/usePositions.ts')
const { installListHistory } = await server.ssrLoadModule('/src/router/listHistory.ts')
const { default: Transactions } = await server.ssrLoadModule('/src/views/TransactionsView.vue')
const { default: Detail } = await server.ssrLoadModule('/src/views/AssetDetailView.vue')

// 真实路由守卫和组件挂载顺序，仅替换宿主节点与网络。
const renderer = createRenderer({
  createElement: () => markRaw({ scrollTop: 0, scrollLeft: 0 }),
  createComment: () => ({}),
  insert() {}, remove() {}, parentNode() {}, nextSibling() {},
})

async function mountList(t, path, { legacy, disabled, respond } = {}) {
  const store = new Map()
  if (legacy) store.set('portfolio-positions-state', JSON.stringify(legacy))
  const requests = []
  session.user = { id: 11 }
  globalThis.window = Object.assign(new EventTarget(), { scrollY: 0, scrollTo(_, top) { this.scrollY = top } })
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, get() {
    if (disabled) throw new Error('storage disabled')
    return {
      getItem: key => store.get(key), setItem: (key, value) => store.set(key, value),
      removeItem: key => store.delete(key),
    }
  } })
  t.mock.method(globalThis, 'fetch', async input => {
    const url = new URL(input, 'https://example.invalid')
    const query = Object.fromEntries(url.searchParams)
    requests.push(query)
    return respond?.(query) ?? Response.json({ count: 50, results: [], totals: {} })
  })
  const state = { requests, store, summaryReady: ref(true) }
  const history = createMemoryHistory()
  const router = createRouter({ history, routes: [
    { path: '/login', name: 'login', component: { render: () => null } },
    { path: '/', name: 'home', component: { setup() {
      const table = ref(null)
      state.home = usePositions(table, () => state.summaryReady.value)
      state.table = table
      return () => h('div', { ref: table })
    } } },
    { path: '/transactions', name: 'transactions', component: { setup(props, context) {
      state.tx = Transactions.setup(props, context)
      return () => h('div', { ref: 'table' }, [h('div', { ref: 'pendingTable' }), h('details', { ref: 'moreFilters' })])
    } } },
    { path: '/assets/:code?', name: 'asset-detail', component: { setup(props, context) {
      state.detail = Detail.setup(props, context)
      return () => null
    } } },
  ] })
  installListHistory(router)
  await router.push(path)
  const app = renderer.createApp(RouterView).provide(ssrContextKey, {}).use(router)
  t.after(() => {
    app.unmount()
    delete globalThis.window
    delete globalThis.sessionStorage
    session.user = null
  })
  app.mount({})
  await settle()
  return { state, router, async enterDetail() {
    await router.push({ name: 'asset-detail', params: { code: '000001' }, state: { back: history.location } })
    window.scrollY = 0
  } }
}

test('总览按渠道翻页，返回时等摘要和持仓渲染后恢复筛选、排序与两处滚动，后续刷新不抢滚动', async t => {
  const { state, router, enterDetail } = await mountList(t, '/?keep=x#anchor')
  await state.home.setGroupBy('channel')
  await state.home.setIncludeZero(true)
  await state.home.setSort('持仓收益')
  await state.home.setPage(2)
  await settle()
  const filters = { group: 'channel', include_zero: '1', ordering: '-holding_gain', page: '2' }
  assert.deepEqual(router.currentRoute.value.query, { keep: 'x', ...filters })
  assert.equal(router.currentRoute.value.hash, '#anchor')
  window.scrollY = 76
  Object.assign(state.table.value, { scrollTop: 145, scrollLeft: 35 })
  await enterDetail()
  state.summaryReady.value = false
  state.detail.goBack()
  await settle()
  assert.equal(router.currentRoute.value.name, 'home')
  assert.deepEqual(state.requests.at(-1), { ...filters, page_size: '1' })
  assert.equal(window.scrollY, 0)
  state.summaryReady.value = true
  await nextTick()
  assert.equal(window.scrollY, 76)
  assert.equal(state.table.value.scrollTop, 145)
  assert.equal(state.table.value.scrollLeft, 35)
  window.scrollY = 123
  await state.home.refresh(true)
  await nextTick()
  assert.equal(window.scrollY, 123)
})

for (const disabled of [false, true]) {
  test(`总览先还原指标条展开状态再定位，独立历史项与用户不串用（存储${disabled ? '禁用' : '可用'}）`, async t => {
    const { state, router, enterDetail } = await mountList(t, '/', { disabled })
    const panels = () => [state.home.showMore.value, state.home.showReturnBasis.value]
    assert.deepEqual(panels(), [false, false])
    state.home.showMore.value = true
    state.home.showReturnBasis.value = true
    window.scrollY = 950
    await enterDetail()
    state.summaryReady.value = false
    router.back()
    await settle()
    assert.deepEqual(panels(), [true, true])
    assert.equal(window.scrollY, 0)
    state.summaryReady.value = true
    await nextTick()
    assert.equal(window.scrollY, 950)
    state.home.showMore.value = false
    await enterDetail()
    await router.push('/')
    await settle()
    assert.deepEqual(panels(), [false, false])
    router.back()
    await settle()
    router.back()
    await settle()
    // 禁用存储时仅保留最近离开的页面。
    if (!disabled) assert.deepEqual(panels(), [false, true])
    state.home.showMore.value = true
    await enterDetail()
    session.user = { id: 12 }
    router.back()
    await settle()
    assert.deepEqual(panels(), [false, false])
  })
}

test('交易浏览器后退保留特殊代码与组合筛选，待确认和流水分页、表格滚动互相独立', async t => {
  let delayed
  const { state, router, enterDetail } = await mountList(t, '/transactions?asset=A%2FB%0A%2B&source=sip&type=buy&status=confirmed&venue=otc&channel_id=12&date_from=2026-01-01&date_to=2026-12-15&ordering=-amount&page=3', {
    respond: query => query.status === 'pending' ? delayed?.promise : undefined,
  })
  const source = router.currentRoute.value.fullPath
  const expected = { ...state.tx.params.value, page_size: '20' }
  assert.equal(expected.asset_code, 'A/B\n+')
  await state.tx.loadPending(2)
  state.tx.moreFilters.value.open = false
  Object.assign(state.tx.table.value, { scrollTop: 85, scrollLeft: 50 })
  state.tx.pendingTable.value.scrollLeft = 123
  window.scrollY = 68
  await enterDetail()
  delayed = Promise.withResolvers()
  router.back()
  await settle()
  assert.equal(router.currentRoute.value.fullPath, source)
  assert.deepEqual(state.requests.slice(-2), [expected, { status: 'pending', page: '2', page_size: '5' }])
  assert.equal(window.scrollY, 0)
  delayed.resolve(Response.json({ count: 11, results: [] }))
  await settle()
  assert.equal(state.tx.pendingPage.value, 2)
  assert.equal(state.tx.page.value, 3)
  assert.equal(state.tx.filtersOpen.value, false)
  assert.equal(state.tx.table.value.scrollTop, 85)
  assert.equal(state.tx.table.value.scrollLeft, 50)
  assert.equal(state.tx.pendingTable.value.scrollLeft, 123)
  assert.equal(window.scrollY, 68)
})

test('旧版持仓标签兼容，失效页回退到第 1 页并更新 URL，不恢复失效页滚动', async t => {
  const { state, router } = await mountList(t, '/', {
    legacy: { group: 'channel', sortColumn: '收益', sortDir: 'asc', page: 9, scrollTop: 50 },
    respond: query => query.page === '9' ? new Response(null, { status: 404 }) : undefined,
  })
  assert.deepEqual(state.requests.map(q => q.page), ['9', '1'])
  assert.equal(state.requests[0].ordering, 'holding_gain')
  assert.equal(router.currentRoute.value.query.page, '1')
  assert.equal(window.scrollY, 0)
  assert.equal(state.store.has('portfolio-positions-state'), false)
})

test('URL 优先于旧缓存，切换账户后不恢复上一账户的滚动', async t => {
  const { state, router, enterDetail } = await mountList(t, '/?ordering=shares', {
    legacy: { group: 'channel', page: 2, scrollTop: 86 },
  })
  assert.equal(state.requests[0].group, 'asset')
  assert.equal(state.requests[0].ordering, 'shares')
  assert.equal(window.scrollY, 0)
  window.scrollY = 118
  await enterDetail()
  session.user = { id: 12 }
  router.back()
  await settle()
  assert.equal(router.currentRoute.value.fullPath, '/')
  assert.equal(state.requests.at(-1).ordering, '-market_value')
  assert.equal(window.scrollY, 0)
})

test('交易流水和待确认原页同时失效时分别回到末页，不保留无效的后退条目和滚动', async t => {
  let shrunk = false
  const { state, router, enterDetail } = await mountList(t, '/transactions?source=manual&page=3', {
    respond: query => {
      if (!shrunk) return
      if (Number(query.page) > 1) return new Response(null, { status: 404 })
      return Response.json({ count: 7, results: [] })
    },
  })
  await state.tx.loadPending(3)
  window.scrollY = 80
  await enterDetail()
  shrunk = true
  router.back()
  await settle()
  assert.equal(router.currentRoute.value.query.page, 'last')
  assert.equal(state.tx.page.value, 1)
  assert.equal(state.tx.pendingPage.value, 2)
  assert.equal(window.scrollY, 0)
  shrunk = false
  window.scrollY = 30
  await state.tx.loadPending(3)
  await state.tx.setParam('page', '3')
  await settle()
  assert.equal(window.scrollY, 30)
})

test('切换账户后浏览器后退不把旧资产筛选提交给新账户', async t => {
  const { state, router, enterDetail } = await mountList(t, '/transactions?asset=A%2FB&status=confirmed')
  await enterDetail()
  session.user = { id: 12 }
  state.requests.length = 0
  router.back()
  await settle()
  assert.equal(router.currentRoute.value.fullPath, '/transactions')
  assert.equal(state.requests.some(q => q.asset_code), false)
})

test('前进到栈末保留原页面，新建同 URL、同位置的分支不继承旧页面', async t => {
  const { state, router } = await mountList(t, '/assets/000001')
  const transactionPage = { path: '/transactions', state: { position: 1, forward: null } }
  await router.push(transactionPage)
  await settle()
  const entry = router.options.history.state.listEntry
  await state.tx.loadPending(2)
  window.scrollY = 425
  state.tx.table.value.scrollTop = 313
  router.back()
  await settle()
  window.scrollY = 0
  router.forward()
  await settle()
  assert.equal(router.options.history.state.listEntry, entry)
  assert.equal(state.tx.pendingPage.value, 2)
  assert.equal(window.scrollY, 425)
  assert.equal(state.tx.table.value.scrollTop, 313)
  router.back()
  await settle()
  window.scrollY = 0
  await router.push(transactionPage)
  await settle()
  assert.notEqual(router.options.history.state.listEntry, entry)
  assert.equal(state.tx.pendingPage.value, 1)
  assert.equal(window.scrollY, 0)
  assert.equal(state.tx.table.value.scrollTop, 0)
})

for (const affected of ['待确认', '流水']) {
  for (const retry of [true, false]) {
    test(`${affected}${retry ? '先失败再重试' : '先成功'}后已手动滚动，另一张表迟到时只恢复自身`, async t => {
      const firstPending = affected === '待确认'
      const delayed = Promise.withResolvers()
      let returning = false
      let failOnce = retry
      const { state, router, enterDetail } = await mountList(t, '/transactions?type=buy&page=2', {
        respond: query => {
          if (!returning) return
          if ((query.status === 'pending') !== firstPending) return delayed.promise
          if (failOnce) {
            failOnce = false
            return new Response(null, { status: 503 })
          }
        },
      })
      await state.tx.loadPending(2)
      window.scrollY = 425
      Object.assign(state.tx.table.value, { scrollTop: 313, scrollLeft: 51 })
      state.tx.pendingTable.value.scrollLeft = 125
      await enterDetail()
      returning = true
      router.back()
      await settle()
      if (retry) {
        assert.ok(firstPending ? state.tx.pendingError.value : state.tx.error.value)
        if (firstPending) await state.tx.loadPending()
        else await state.tx.load()
        await nextTick()
      }
      assert.equal(window.scrollY, 0)
      if (firstPending) {
        assert.equal(state.tx.pendingTable.value.scrollLeft, retry ? 0 : 125)
        state.tx.pendingTable.value.scrollLeft = 62
      } else {
        assert.equal(state.tx.table.value.scrollTop, retry ? 0 : 313)
        Object.assign(state.tx.table.value, { scrollTop: 77, scrollLeft: 62 })
      }
      window.scrollY = 80
      window.dispatchEvent(new Event('scroll'))
      delayed.resolve(Response.json({ count: 40, results: [] }))
      await settle()
      assert.equal(window.scrollY, 80)
      assert.equal(state.tx.pendingTable.value.scrollLeft, firstPending ? 62 : 125)
      assert.equal(state.tx.table.value.scrollTop, firstPending ? 313 : 77)
      assert.equal(state.tx.table.value.scrollLeft, firstPending ? 51 : 62)
    })
  }

  for (const status of [404, 503]) {
    test(`仅${affected}返回 ${status}，另一张表和页面正常恢复，重试不抢滚动`, async t => {
      let failing = false
      const pending = affected === '待确认'
      const { state, router, enterDetail } = await mountList(t, '/transactions?type=buy&page=2', {
        respond: query => {
          if (!failing || (query.status === 'pending') !== pending) return
          if (query.page === '2') return new Response(null, { status })
          return Response.json({ count: 5, results: [] })
        },
      })
      await state.tx.loadPending(2)
      window.scrollY = 425
      state.tx.table.value.scrollTop = 313
      state.tx.pendingTable.value.scrollLeft = 156
      await enterDetail()
      failing = true
      router.back()
      await settle()
      assert.equal(window.scrollY, 425)
      assert.equal(state.tx.table.value.scrollTop, pending ? 313 : 0)
      assert.equal(state.tx.pendingTable.value.scrollLeft, pending ? 0 : 156)
      window.scrollY = 120
      state.tx.table.value.scrollTop = 172
      state.tx.pendingTable.value.scrollLeft = 42
      failing = false
      if (pending) await state.tx.loadPending(2)
      else if (status === 404) await state.tx.setParam('page', '2')
      else await state.tx.load()
      await settle()
      assert.equal(window.scrollY, 120)
      assert.equal(state.tx.table.value.scrollTop, 172)
      assert.equal(state.tx.pendingTable.value.scrollLeft, 42)
    })
  }
}

for (const sameUser of [true, false]) {
  test(`登录过期回跳，${sameUser ? '原账户保留' : '新账户清除'}列表筛选`, async t => {
    const source = '/transactions?asset=A%2FB&channel_id=82&page=2'
    const { state, router } = await mountList(t, source)
    session.user = null
    // createWebHistory 在 replace 时保留条目字段，内存历史需要显式传入。
    await router.replace({ name: 'login', query: { redirect: source }, state: { ...router.options.history.state } })
    state.requests.length = 0
    session.user = { id: sameUser ? 11 : 12 }
    await router.replace(router.currentRoute.value.query.redirect)
    await settle()
    assert.equal(router.currentRoute.value.path, '/transactions')
    assert.deepEqual(router.currentRoute.value.query, sameUser ? router.resolve(source).query : {})
    assert.deepEqual(state.requests[0], sameUser
      ? { asset_code: 'A/B', channel_id: '82', page: '2', page_size: '20' }
      : { page_size: '20' })
  })
}

test('禁用存储时仍可从详情返回，直接进入或站外来源则回首页', async t => {
  const { state, router, enterDetail } = await mountList(t, '/assets/000001', { disabled: true })
  state.detail.goBack()
  await settle()
  assert.equal(router.currentRoute.value.name, 'home')
  await router.push('/transactions?page=2')
  await settle()
  window.scrollY = 90
  await enterDetail()
  state.detail.goBack()
  await settle()
  assert.equal(router.currentRoute.value.fullPath, '/transactions?page=2')
  assert.equal(window.scrollY, 90)
  await router.push({ path: '/assets/000001', state: { back: '//outside.invalid/transactions' } })
  state.detail.goBack()
  await settle()
  assert.equal(router.currentRoute.value.name, 'home')
})
