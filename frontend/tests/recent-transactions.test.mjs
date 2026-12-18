import assert from 'node:assert/strict'
import test from 'node:test'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer({ userId: 1 })
const { default: RecentTransactions } = await server.ssrLoadModule('/src/components/asset-detail/RecentTransactions.vue')
const { default: TransactionsView } = await server.ssrLoadModule('/src/views/TransactionsView.vue')

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/transactions', name: 'transactions', component: TransactionsView }],
  })
}

function renderRecent(transactions, code = '000001') {
  return renderToString(createSSRApp(RecentTransactions, { transactions, code }).use(makeRouter()))
}

const row = {
  id: 1, trade_date: '2026-11-25', type: 'buy', source: 'sip', status: 'pending',
  channel_name: '已归档银行', currency: 'USD', amount: '1500.00', shares: null, nav: null, fee: null,
}

test('时间线保持流水的日期和同日顺序，最多十笔，定投申购份额待定', async () => {
  const transactions = Array.from({ length: 11 }, (_, i) => ({
    ...row, id: 11 - i, trade_date: i < 2 ? row.trade_date : '2026-11-24', channel_name: '银行' + (11 - i),
  }))
  const html = await renderRecent(transactions)
  assert.equal(html.match(/<time /g).length, 10)
  assert.match(html, /2026-11-25.*银行11<.*银行10<.*2026-11-24.*银行9</)
  assert.doesNotMatch(html, /银行1</)
  assert.match(html, /定投买入.*1,500\.00 USD.*待定.*—.*待确认/)
  assert.doesNotMatch(html, /手续费/)
  assert.match(html, /href="\/transactions\?asset=000001".*>查看全部 →</)
})

test('部分赎回区分延期和取消，按原币展示回单金额、净款、手续费和份额', async () => {
  const sell = {
    ...row, type: 'sell', source: 'manual', shares: '4.0000', confirmed_shares: '2.1234',
    amount: '19.11', net_proceeds: '18.86', fee: '0.25', nav: '9.0000',
  }
  const html = await renderRecent([
    { ...sell, id: 2, remaining_shares: '1.8766' },
    { ...sell, status: 'confirmed', cancelled_shares: '1.8766', nav: null },
  ])
  assert.match(html, /卖出.*已归档银行.*19\.11 USD.*净款 18\.86 USD.*手续费 0\.25 USD/)
  assert.match(html, /4\.00.*成交 2\.1234.*待办理 1\.8766.*9\.0000 USD.*部分成交，余量延期/)
  assert.match(html, /已取消 1\.8766.*—.*部分成交，已结束/)
})

test('保留申购失败的零确认额、退款、已作废和现金分红状态', async () => {
  const html = await renderRecent([
    { ...row, id: 3, status: 'failed', confirmed_amount: '0.00', refund_amount: '1500.00' },
    { ...row, id: 2, status: 'voided' },
    { ...row, source: 'manual', type: 'cash_dividend', status: 'confirmed', fee: '0.00' },
  ])
  assert.match(html, /确认 0\.00 USD.*应退 1,500\.00 USD.*未成交.*申购失败，全额应退/)
  assert.match(html, /已作废.*现金分红.*手续费 0\.00 USD.*已确认/)
})

test('空交易仍提供查看全部，特殊代码经过浏览器和路由解析后保持原值', async () => {
  const router = makeRouter()
  for (const code of ['A/B', 'A\nB', 'A\tB', '%2F', '# ?&+', '份额']) {
    const html = await renderRecent([], code)
    assert.match(html, /暂无交易记录/)
    const href = html.match(/href="([^"]+)"/)[1]
    const url = new URL(href, 'https://example.invalid')
    assert.equal(url.pathname, '/transactions')
    assert.equal(router.resolve(url.pathname + url.search).query.asset, code)
  }
})

test('含换行的资产代码在交易筛选框和 API 请求中都与同名单行代码区分', async t => {
  const router = makeRouter()
  const requests = []
  t.mock.method(globalThis, 'fetch', async url => {
    const params = new URL(url, 'https://example.invalid').searchParams
    if (params.has('asset_code')) requests.push(params.get('asset_code'))
    return Response.json({ count: 0, results: [] })
  })
  await router.push('/transactions?asset=A%0AB')
  const multiline = await renderToString(createSSRApp(TransactionsView).use(router))
  assert.match(multiline, /id="transaction-asset"[^>]*>A↵B<\/button>/)
  await router.push('/transactions?asset_code=AB')
  const single = await renderToString(createSSRApp(TransactionsView).use(router))
  assert.match(single, /id="transaction-asset"[^>]*>AB<\/button>/)
  assert.deepEqual(requests, ['A\nB', 'AB'])
})

test('查看全部预填资产代码，仅筛选交易流水，翻页和排序保留资产，手动清空不恢复别名', async t => {
  const router = makeRouter()
  const html = await renderRecent([row], 'A/B+C')
  await router.push(html.match(/href="([^"]+)"/)[1])
  const requests = []
  t.mock.method(globalThis, 'fetch', async url => {
    requests.push(Object.fromEntries(new URL(url, 'https://example.invalid').searchParams))
    return Response.json({ count: 0, results: [] })
  })
  let view
  const app = createSSRApp({
    ...TransactionsView,
    setup(props, ctx) {
      view = TransactionsView.setup(props, ctx)
      return view
    },
  }).use(router)
  const page = await renderToString(app)
  assert.match(page, /<button[^>]*aria-expanded="true".*id="transaction-asset"[^>]*>A\/B\+C<\/button>/s)
  assert.deepEqual(requests, [{ asset_code: 'A/B+C', page_size: '20' }, { page_size: '5', page: '1', status: 'pending' }])
  await view.setParam('page', '2')
  assert.deepEqual(router.currentRoute.value.query, { asset: 'A/B+C', page: '2' })
  await view.setParam('ordering', 'amount')
  assert.deepEqual(view.params.value, { asset_code: 'A/B+C', ordering: 'amount' })
  await view.setParam('asset_code', '')
  assert.deepEqual(router.currentRoute.value.query, { ordering: 'amount' })
  await router.push('/transactions?channel_id=99&date_from=2026-12-16&asset=A&source=sip&page=3&ordering=amount#list')
  await view.clearInvalidChannel()
  assert.deepEqual(router.currentRoute.value.query, {
    date_from: '2026-12-16', asset: 'A', source: 'sip', ordering: 'amount',
  })
  assert.equal(router.currentRoute.value.hash, '#list')
  await router.push('/transactions?asset=A&asset_code=B&page=3&source=sip&form=transfer')
  assert.equal(view.params.value.asset_code, 'B')
  await view.setParam('asset_code', 'C')
  assert.deepEqual(router.currentRoute.value.query, { asset_code: 'C', source: 'sip', form: 'transfer' })
  await router.push('/transactions?asset=A&page=2&ordering=-amount&form=transfer')
  await view.reset()
  assert.deepEqual(router.currentRoute.value.query, { form: 'transfer' })
  assert.deepEqual(view.params.value, {})
})

test('交易日期支持单日、反向跨月区间和重新选择，闰年二月包含 29 日', async () => {
  const { default: DateFilter } = await server.ssrLoadModule('/src/components/transactions/DateFilter.vue')
  let calendar
  const html = await renderToString(createSSRApp({
    ...DateFilter,
    setup(props, ctx) {
      calendar = DateFilter.setup(props, ctx)
      calendar.open()
      return calendar
    },
  }, { from: '2024-02-29', to: '2024-02-29' }))
  assert.match(html, /<span[^>]*>2024-02-29<\/span>/)
  assert.equal(calendar.days.value.length, 29)
  calendar.pick('2024-02-29')
  assert.equal(calendar.rangeEnd.value, '2024-02-29')
  calendar.shift(-1)
  assert.equal(calendar.month.value, '2024-01')
  calendar.pick('2024-01-31')
  assert.equal(calendar.rangeStart.value, '2024-01-31')
  assert.equal(calendar.rangeEnd.value, '2024-02-29')
  calendar.pick('2024-01-17')
  assert.equal(calendar.rangeStart.value, '2024-01-17')
  assert.equal(calendar.rangeEnd.value, '2024-01-17')
})

test('交易日期同时更新两个边界，清除日期保留其余筛选并回到首页', async t => {
  const router = makeRouter()
  t.mock.method(globalThis, 'fetch', async () => Response.json({ count: 0, results: [] }))
  await router.push('/transactions?source=sip&page=3&date_from=2024-02-29')
  let view
  const html = await renderToString(createSSRApp({
    ...TransactionsView,
    setup(props, ctx) {
      view = TransactionsView.setup(props, ctx)
      return view
    },
  }).use(router))
  assert.match(html, /2024-02-29 起/)
  await view.setDates('2024-03-01', '2024-03-01')
  assert.deepEqual(router.currentRoute.value.query, { source: 'sip', date_from: '2024-03-01', date_to: '2024-03-01' })
  await view.setDates('2024-02-29', '2024-03-01')
  assert.deepEqual(router.currentRoute.value.query, { source: 'sip', date_from: '2024-02-29', date_to: '2024-03-01' })
  await view.setDates('', '')
  assert.deepEqual(router.currentRoute.value.query, { source: 'sip' })
})
