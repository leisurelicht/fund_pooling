import assert from 'node:assert/strict'
import test from 'node:test'
import { createSSRApp, effectScope } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { default: App } = await server.ssrLoadModule('/src/App.vue')
const { session } = await server.ssrLoadModule('/src/auth/session.ts')
const { useMobile } = await server.ssrLoadModule('/src/composables/useMobile.ts')

function screen(t, matches) {
  const media = Object.assign(new EventTarget(), { matches })
  globalThis.window = {
    matchMedia(query) {
      assert.equal(query, '(max-width: 768px)')
      return media
    },
  }
  t.after(() => { delete globalThis.window })
  return mobile => {
    media.matches = mobile
    media.dispatchEvent(new Event('change'))
  }
}

async function renderPage(path) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: ['/', '/transactions', '/sips', '/analysis', '/settings', '/login', '/status'].map(url => ({
      path: url,
      component: { render: () => '页面内容' },
      meta: { bare: url === '/status', public: url === '/login' },
    })),
  })
  await router.push(path)
  return renderToString(createSSRApp(App).use(router))
}

test('跨过移动端断点时立即切换布局，卸载后解除监听', t => {
  const resize = screen(t, false)
  const scope = effectScope()
  const mobile = scope.run(useMobile)
  assert.equal(mobile.value, false)
  resize(true)
  assert.equal(mobile.value, true)
  resize(false)
  assert.equal(mobile.value, false)
  scope.stop()
  resize(true)
  assert.equal(mobile.value, false)
})

test('登录后的页面只渲染一套主导航，窄屏四项，桌面五项，当前入口随查询参数保持高亮', async t => {
  const resize = screen(t, true)
  session.user = { id: 1, username: 'fixture_user' }
  t.after(() => { session.user = null })
  for (const mobile of [true, false]) {
    resize(mobile)
    const html = await renderPage('/transactions?page=2')
    const count = mobile ? 4 : 5
    assert.equal(html.match(/<nav\b/g)?.length, 1)
    assert.equal(html.includes('class="bottom-tabs"'), mobile)
    assert.equal(html.includes('class="topbar__nav"'), !mobile)
    assert.equal(html.includes('href="/analysis"'), !mobile)
    assert.equal(html.match(/aria-current="page"/g)?.length, 1)
    const active = html.match(/<a\b[^>]*aria-current="page"[^>]*>/)?.[0]
    assert.match(active, /href="\/transactions"/)
    assert.match(active, /nav-link--active/)
    assert.equal(html.match(/<a\b/g)?.length, count)
    assert.equal(html.match(/<svg\b[^>]*viewBox="0 0 24 24"[^>]*stroke="currentColor"[^>]*stroke-width="1.75"/g)?.length, count)
    assert.match(html, /aria-label="fixture_user"/)
  }
})

test('窄屏下登录页、运维页和会话失效时都不显示站点导航', async t => {
  screen(t, true)
  session.user = { id: 1, username: 'fixture_user' }
  t.after(() => { session.user = null })
  assert.doesNotMatch(await renderPage('/status'), /<header|<nav/)
  session.user = null
  assert.doesNotMatch(await renderPage('/login'), /<header|<nav/)
  assert.doesNotMatch(await renderPage('/'), /<header|<nav/)
})
