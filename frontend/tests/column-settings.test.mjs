import assert from 'node:assert/strict'
import test from 'node:test'
import { createRenderer, createSSRApp, nextTick, ref, ssrContextKey } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { useColumnSettings, useColumnSync } = await server.ssrLoadModule('/src/composables/useColumnSettings.ts')
const { default: Panel } = await server.ssrLoadModule('/src/components/overview/ColumnSettings.vue')
const storageKey = 'position-columns'
const keys = [
  'asset_name', 'asset_type', 'channel_name', 'venue', 'shares', 'cost_per_share', 'latest_price',
  'market_value', 'holding_gain', 'asset_code', 'currency', 'holding_gain_pct', 'cumulative_gain_pct',
  'remaining_cost', 'realized_gain', 'holding_days', 'weight', 'fee_total',
]
const cards = ['asset_name', 'venue', 'market_value', 'holding_gain_pct']
const order = columns => columns.allColumns.value.map(c => c.key)
const shown = columns => columns.visibleColumns.value.map(c => c.key)

// 使用真实挂载、断点切换及存储监听，只替换宿主 DOM 和浏览器存储。
const renderer = createRenderer({
  createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {},
})

function browser(t, value = null) {
  const media = Object.assign(new EventTarget(), { matches: true })
  const writes = []
  const storage = {
    getItem(key) { return key === storageKey ? value : null },
    setItem(key, raw) {
      assert.equal(key, storageKey)
      value = raw
      writes.push(JSON.parse(raw))
    },
  }
  globalThis.window = Object.assign(new EventTarget(), { localStorage: storage, matchMedia: () => media })
  globalThis.document = new EventTarget()
  const phone = useColumnSettings(ref(true))
  const desktop = useColumnSettings(ref(false))
  let app
  let panel
  function mount() {
    app?.unmount()
    app = renderer.createApp({
      setup(_props, ctx) {
        useColumnSync()
        panel = Panel.setup({ open: true }, ctx)
        return () => null
      },
    })
    app.provide(ssrContextKey, {}).mount({})
  }
  mount()
  t.after(() => {
    app.unmount()
    delete globalThis.window
    delete globalThis.document
  })
  return {
    phone, desktop, panel, storage, writes, mount,
    async resize(mobile) {
      media.matches = mobile
      media.dispatchEvent(new Event('change'))
      await nextTick()
    },
    remote(raw, key = storageKey) {
      value = raw
      window.dispatchEvent(Object.assign(new Event('storage'), { key, storageArea: storage }))
    },
    async html() {
      const ctx = {}
      await renderToString(createSSRApp(Panel, { open: true }), ctx)
      return ctx.teleports.body
    },
  }
}

test('窄屏固定顺序只保留 18 个开关，切回桌面沿用独立拖拽顺序', async t => {
  const { phone, desktop, panel, resize, html, writes } = browser(t)
  const mobile = await html()
  assert.equal(mobile.match(/role="switch"/g).length, 18)
  assert.equal(mobile.match(/draggable="false"/g).length, 18)
  assert.doesNotMatch(mobile, /cs__handle|拖拽排序/)
  assert.match(mobile, /收益率 可见.*重置为默认/)
  const event = { preventDefault() {}, dataTransfer: { setData() {}, getData() { return 'venue' } } }
  panel.onDragStart(event, 'shares')
  assert.equal(panel.dragKey.value, null)
  panel.onDrop(event, 'asset_name')
  phone.reorder('shares', 'asset_name')
  assert.equal(writes.length, 0)
  await resize(false)
  const full = await html()
  assert.equal(full.match(/class="cs__handle"/g).length, 18)
  assert.equal(full.match(/draggable="true"/g).length, 18)
  panel.onDragStart(event, 'market_value')
  panel.onDrop(event, 'asset_name')
  assert.equal(order(desktop)[0], 'market_value')
  panel.onDragStart(event, 'asset_name')
  panel.onDragOver(event, 'shares')
  await resize(true)
  assert.equal(panel.dragKey.value, null)
  assert.equal(panel.dropTarget.value, null)
  panel.onDrop(event, 'shares')
  await resize(false)
  panel.onDrop(event, 'shares')
  assert.equal(writes.length, 1)
  assert.deepEqual(order(phone), keys)
  assert.equal(order(desktop)[0], 'market_value')
})

test('默认桌面九列与手机四项并存，显式切换收益率共享，手机重置不改桌面顺序', t => {
  const { phone, desktop, mount, writes } = browser(t)
  assert.deepEqual(shown(desktop), keys.slice(0, 9))
  assert.deepEqual(shown(phone), cards)
  desktop.reorder('shares', 'asset_name')
  desktop.toggle('weight')
  mount()
  assert.deepEqual(shown(phone), cards)
  assert.equal(phone.isVisible('weight'), true)
  phone.toggle('holding_gain_pct')
  assert.equal(writes.at(-1).find(item => item.key === 'holding_gain_pct').visible, false)
  mount()
  assert.deepEqual(shown(phone), cards.slice(0, 3))
  assert.equal(desktop.isVisible('holding_gain_pct'), false)
  desktop.toggle('holding_gain_pct')
  assert.deepEqual(shown(phone), cards)
  assert.ok(shown(desktop).includes('holding_gain_pct'))
  phone.toggle('shares')
  assert.equal(desktop.isVisible('shares'), false)
  phone.reset()
  mount()
  assert.deepEqual(shown(phone), cards)
  assert.equal(order(desktop)[0], 'shares')
  assert.equal(desktop.isVisible('shares'), true)
  assert.equal(desktop.isVisible('weight'), false)
  assert.equal(desktop.isVisible('holding_gain_pct'), false)
  desktop.reset()
  assert.deepEqual(order(desktop), keys)
  assert.deepEqual(shown(desktop), keys.slice(0, 9))
})

test('显隐和拖拽顺序跨标签同步，读取不回写', t => {
  const orderAtStart = keys.toReversed().map(key => ({
    key, visible: key === 'holding_gain_pct' || key === 'venue' ? false : null,
  }))
  const { phone, desktop, remote, writes } = browser(t, JSON.stringify(orderAtStart))
  assert.deepEqual(order(phone), keys)
  assert.deepEqual(shown(phone), ['asset_name', 'market_value'])
  assert.deepEqual(order(desktop), keys.toReversed())
  assert.equal(desktop.isVisible('shares'), true)
  assert.ok(order(desktop).indexOf('venue') < order(desktop).indexOf('asset_name'))
  remote('[]', 'unrelated-key')
  assert.equal(phone.isVisible('venue'), false)
  remote(JSON.stringify(keys.map(key => ({ key, visible: key === 'holding_gain_pct' ? true : null }))))
  assert.equal(desktop.isVisible('holding_gain_pct'), true)
  assert.deepEqual(shown(phone), cards)
  remote('{')
  assert.deepEqual(shown(desktop), keys.slice(0, 9))
  remote(null, null)
  assert.deepEqual(shown(phone), cards)
  assert.equal(writes.length, 0)
})

test('不完整、重复、未知或错误类型的列设置整组回到默认值', t => {
  const { desktop, remote, writes } = browser(t)
  const order = keys.map(key => ({ key, visible: false }))
  for (const first of [null, order[1], { key: 'invalid', visible: true }, { key: keys[0], visible: 'false' }]) {
    remote(JSON.stringify([first, ...order.slice(1)]))
    assert.deepEqual(shown(desktop), keys.slice(0, 9))
  }
  remote(JSON.stringify(order.slice(1)))
  assert.deepEqual(shown(desktop), keys.slice(0, 9))
  assert.equal(writes.length, 0)
})

test('本地存储不可用时仍能修改，提示用户，恢复写入后保存完整状态', async t => {
  const { phone, desktop, storage, html, mount, writes } = browser(t)
  const write = storage.setItem
  storage.setItem = () => { throw new Error('storage blocked') }
  phone.toggle('market_value')
  mount()
  assert.equal(desktop.isVisible('market_value'), false)
  assert.match(await html(), /无法保存列设置/)
  storage.setItem = write
  phone.toggle('holding_gain_pct')
  assert.equal(writes.length, 1)
  assert.equal(writes[0].find(item => item.key === 'market_value').visible, false)
  assert.doesNotMatch(await html(), /无法保存列设置/)
})
