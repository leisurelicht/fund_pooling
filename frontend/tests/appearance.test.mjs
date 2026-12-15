import assert from 'node:assert/strict'
import test from 'node:test'
import { effectScope, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { setupAppearance, useAppearance } = await server.ssrLoadModule('/src/composables/useAppearance.ts')
const { default: Card } = await server.ssrLoadModule('/src/components/settings/AppearanceCard.vue')

function browser(t, stored = null, dark = false) {
  const media = Object.assign(new EventTarget(), { matches: dark })
  const root = {}
  const writes = []
  const storage = {
    getItem(key) { return key === 'preferes-ui' ? stored : null },
    setItem(key, value) {
      writes.push([key, JSON.parse(value)])
      if (key === 'preferes-ui') stored = value
    },
  }
  globalThis.document = { documentElement: { dataset: root } }
  globalThis.window = Object.assign(new EventTarget(), {
    matchMedia(query) {
      assert.equal(query, '(prefers-color-scheme: dark)')
      return media
    },
    localStorage: storage,
  })
  let scope
  function mount() {
    scope?.stop()
    scope = effectScope()
    scope.run(setupAppearance)
  }
  t.after(() => {
    scope.stop()
    delete globalThis.document
    delete globalThis.window
  })
  mount()
  return {
    ...useAppearance(), root, writes, mount, storage,
    stop() { scope.stop() },
    system(matches) {
      media.matches = matches
      media.dispatchEvent(new Event('change'))
    },
    otherTab(value, key = 'preferes-ui') {
      stored = value
      window.dispatchEvent(Object.assign(new Event('storage'), { key, storageArea: storage }))
    },
  }
}

test('未设置时跟随系统并默认红涨绿跌，不因系统变化写入偏好，卸载后移除监听', async t => {
  const { root, system, writes, stop } = browser(t)
  assert.deepEqual(root, { theme: 'light', greenUp: 'false' })
  const html = await renderToString(h(Card))
  assert.equal(html.match(/type="radio"/g).length, 3)
  assert.match(html, /value="system" checked/)
  assert.match(html, /role="switch" aria-label="绿涨红跌" aria-checked="false"/)
  system(true)
  assert.equal(root.theme, 'dark')
  stop()
  system(false)
  assert.equal(root.theme, 'dark')
  assert.deepEqual(writes, [])
})

test('主题与涨跌分别即时生效，重载后保留；固定主题忽略系统，改回跟随立即读取系统', async t => {
  const { root, update, writes, mount, system } = browser(t)
  update({ theme: 'dark' })
  assert.deepEqual(root, { theme: 'dark', greenUp: 'false' })
  update({ greenUp: true })
  assert.deepEqual(root, { theme: 'dark', greenUp: 'true' })
  mount()
  assert.deepEqual(root, { theme: 'dark', greenUp: 'true' })
  const html = await renderToString(h(Card))
  assert.match(html, /value="dark" checked/)
  assert.match(html, /aria-checked="true"/)
  update({ theme: 'light' })
  system(true)
  assert.equal(root.theme, 'light')
  update({ theme: 'system' })
  assert.deepEqual(root, { theme: 'dark', greenUp: 'true' })
  assert.deepEqual(writes, [
    ['preferes-ui', { theme: 'dark', greenUp: false }],
    ['preferes-ui', { theme: 'dark', greenUp: true }],
    ['preferes-ui', { theme: 'light', greenUp: true }],
    ['preferes-ui', { theme: 'system', greenUp: true }],
  ])
})

test('非法偏好回退，其他标签页更新和清除后同步，不循环写回或响应无关键', t => {
  const { root, otherTab, writes, stop } = browser(t, '{', true)
  assert.deepEqual(root, { theme: 'dark', greenUp: 'false' })
  otherTab('{"theme":"light","greenUp":true}')
  assert.deepEqual(root, { theme: 'light', greenUp: 'true' })
  otherTab('{"theme":"invalid","greenUp":"false"}')
  assert.deepEqual(root, { theme: 'dark', greenUp: 'false' })
  otherTab('{"theme":"light","greenUp":true}', 'another-key')
  assert.deepEqual(root, { theme: 'dark', greenUp: 'false' })
  otherTab('{"theme":"light","greenUp":true}')
  otherTab(null, null)
  assert.deepEqual(root, { theme: 'dark', greenUp: 'false' })
  stop()
  otherTab('{"theme":"light","greenUp":true}')
  assert.deepEqual(root, { theme: 'dark', greenUp: 'false' })
  assert.deepEqual(writes, [])
})

test('存储不可用时仍能切换并提示仅本页生效，恢复后完整保存', async t => {
  const { root, update, mount, storage, writes } = browser(t)
  Object.defineProperty(window, 'localStorage', {
    get() { throw new Error('blocked') }, configurable: true,
  })
  mount()
  update({ theme: 'dark' })
  assert.deepEqual(root, { theme: 'dark', greenUp: 'false' })
  assert.match(await renderToString(h(Card)), /无法保存外观设置/)
  Object.defineProperty(window, 'localStorage', { value: storage })
  update({ greenUp: true })
  assert.deepEqual(writes, [['preferes-ui', { theme: 'dark', greenUp: true }]])
  assert.doesNotMatch(await renderToString(h(Card)), /无法保存外观设置/)
})
