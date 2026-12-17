import assert from 'node:assert/strict'
import test from 'node:test'
import { createRenderer, createSSRApp, h, markRaw, nextTick, reactive, ssrContextKey } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { default: Dialog } = await server.ssrLoadModule('/src/components/entry/EntryDialog.vue')
const { default: RecordEntry } = await server.ssrLoadModule('/src/components/entry/RecordEntry.vue')
const { default: Transfer } = await server.ssrLoadModule('/src/components/transactions/TransferForm.vue')
const { ledgerReceipt } = await server.ssrLoadModule('/src/stores/ledger.ts')

test('记账回执包含自动补齐的完整区间，无资金变动时不提示补算', async t => {
  t.after(() => { ledgerReceipt.value = null })
  const router = createRouter({ history: createMemoryHistory(), routes: [] })
  async function receipt(ranges) {
    ledgerReceipt.value = { id: 7, status: 'pending', recalculate_ranges: ranges }
    const context = {}
    await renderToString(createSSRApp(RecordEntry).use(router), context)
    return context.teleports.body
  }
  assert.match(await receipt([
    { from_date: '2025-11-01', to_date: '2026-10-31' },
    { from_date: '2026-11-01', to_date: '2026-11-20' },
  ]), /自动补齐并重算 2025-11-01 至 2026-11-20 的快照/)
  assert.match(await receipt([{ from_date: '2026-11-17', to_date: '2026-11-17' }]), /重算 2026-11-17 的快照/)
  assert.doesNotMatch(await receipt([]), /补齐|重算/)
})

async function renderEntry(type) {
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/transactions', name: 'transactions', component: Transfer },
  ] })
  const app = createSSRApp(type === 'transfer' ? Transfer : {
    ...RecordEntry,
    setup(props, ctx) {
      const entry = RecordEntry.setup(props, ctx)
      entry.openEntry()
      entry.type.value = type
      return entry
    },
  })
  const context = {}
  await renderToString(app.use(router), context)
  return context.teleports.body
}

test('所有记账类型复用同一模态标题和底栏，初始未选择类型不可提交', async t => {
  t.mock.method(globalThis, 'fetch', async () => Response.json([]))
  for (const kind of ['', 'buy', 'sell', 'opening_balance', 'cash_dividend', 'reinvest_dividend', 'share_adjustment', 'transfer']) {
    const html = await renderEntry(kind)
    assert.match(html, /<dialog .*closedby="closerequest".*re__close.*re__title.*re__body/s)
    assert.equal(html.match(/\bre__footer(?=[" ])/g)?.length, 1, kind)
    assert.equal(html.match(/type="submit"/g)?.length, 1, kind)
    assert.match(html, /type="submit" disabled[^>]*>(提交|确认转移)/)
    if (!kind) assert.doesNotMatch(html, /<form/)
    else assert.match(html, /<form.*re__footer.*<\/form>/s)
    if (kind === 'transfer') assert.match(html, /持仓转移.*转出渠道.*转入渠道/)
    else assert.match(html, /记一笔.*选择交易类型/)
  }
})

// 使用真实 Vue 组件和生命周期，仅替换浏览器的原生对话框、可视视口和滚动节点。
function mountDialog(t) {
  const viewport = Object.assign(new EventTarget(), { height: 667, offsetTop: 0, scale: 1 })
  globalThis.window = { visualViewport: viewport, innerWidth: 375 }
  const values = new Map()
  const root = markRaw({
    style: { setProperty: (name, value) => values.set(name, value) },
    showModal: t.mock.fn(), close: t.mock.fn(),
  })
  const body = markRaw({
    scrollTop: 0, scrollHeight: 920, querySelector: t.mock.fn(() => null),
    getBoundingClientRect: () => ({ top: 53, bottom: viewport.height - 52 }),
  })
  const renderer = createRenderer({
    createElement: tag => tag === 'dialog' ? root : body,
    insert() {}, remove() {}, parentNode() {}, nextSibling() {},
  })
  const props = reactive({ busy: false, pending: false, error: '' })
  const close = t.mock.fn()
  let dialog
  const app = renderer.createApp({ setup() {
    dialog = Dialog.setup(props, { emit: close, expose() {} })
    return () => h('dialog', { ref: 'dialog' }, [h('div', { ref: 'body' })])
  } }).provide(ssrContextKey, {})
  t.after(() => {
    if (!root.close.mock.callCount()) app.unmount()
    delete globalThis.window
  })
  app.mount({})
  return { viewport, values, root, body, props, close, dialog, app }
}

test('平台关闭请求在保存中被拦截，失败提示与原样重试自动滚入视野', async t => {
  const { root, body, props, dialog, close } = mountDialog(t)
  assert.equal(root.showModal.mock.callCount(), 1)
  props.busy = true
  dialog.close()
  assert.equal(close.mock.callCount(), 0)
  props.busy = false
  props.error = '该日期没有可用份额'
  await nextTick()
  assert.equal(body.scrollTop, body.scrollHeight)
  body.scrollTop = 0
  props.error = ''
  props.pending = true
  await nextTick()
  assert.equal(body.scrollTop, body.scrollHeight)
  dialog.close()
  assert.deepEqual(close.mock.calls[0].arguments, ['close'])
})

test('键盘弹出后露出被挡输入框和首行搜索结果，手动滚动不抢位置', t => {
  const { viewport, body } = mountDialog(t)
  const field = { top: 560, bottom: 596, search: false }
  body.querySelector.mock.mockImplementation(() => ({
    getBoundingClientRect: () => field,
    matches: selector => field.search && selector === '.as__input',
  }))
  viewport.height = 315
  viewport.dispatchEvent(new Event('resize'))
  assert.equal(body.scrollTop, 596 - (315 - 52))
  body.scrollTop = 0
  viewport.dispatchEvent(new Event('scroll'))
  assert.equal(body.scrollTop, 0)
  Object.assign(field, { top: 173, bottom: 211, search: true })
  viewport.height = 280
  viewport.dispatchEvent(new Event('resize'))
  assert.equal(body.scrollTop, 211 + 56 - (280 - 52))
  Object.assign(field, { top: 43, bottom: 81, search: false })
  viewport.dispatchEvent(new Event('resize'))
  assert.equal(body.scrollTop, 29)
})

test('键盘与安全区同时变化时以表单实际边界定位，不重复扣除底部横条', t => {
  const { viewport, body } = mountDialog(t)
  const field = { top: 242, bottom: 278 }
  body.querySelector.mock.mockImplementation(() => ({ getBoundingClientRect: () => field, matches: () => false }))
  const bounds = { top: 47 + 53, bottom: 340 - 52 - 34 }
  body.getBoundingClientRect = () => bounds
  viewport.height = 340
  viewport.dispatchEvent(new Event('resize'))
  assert.equal(body.scrollTop, 24)
  // 收起键盘，底部安全区取消后，在边界内的输入框不应再触发滚动。
  viewport.height = 844
  bounds.bottom = 844 - 52
  Object.assign(field, { top: bounds.bottom - 36, bottom: bounds.bottom })
  viewport.dispatchEvent(new Event('resize'))
  assert.equal(body.scrollTop, 24)
  Object.assign(field, { top: 80, bottom: 116 })
  viewport.dispatchEvent(new Event('resize'))
  assert.equal(body.scrollTop, 4)
})

test('软键盘改变可视高度或顶部偏移时跟随视口，缩放及关闭后停止覆盖布局', t => {
  const { viewport, values, root, app } = mountDialog(t)
  assert.equal(values.get('--entry-height'), '667px')
  viewport.height = 310
  viewport.dispatchEvent(new Event('resize'))
  assert.equal(values.get('--entry-height'), '310px')
  viewport.offsetTop = 47
  viewport.dispatchEvent(new Event('scroll'))
  assert.equal(values.get('--entry-top'), '47px')
  viewport.scale = 2
  viewport.dispatchEvent(new Event('resize'))
  assert.equal(values.get('--entry-height'), '')
  assert.equal(values.get('--entry-top'), '')
  app.unmount()
  assert.equal(root.close.mock.callCount(), 1)
  viewport.scale = 1
  viewport.dispatchEvent(new Event('resize'))
  viewport.dispatchEvent(new Event('scroll'))
  assert.equal(values.get('--entry-height'), '')
  assert.equal(values.get('--entry-top'), '')
})
