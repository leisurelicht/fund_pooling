import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { createSSRApp, effectScope } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createMemoryHistory } from 'vue-router'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { default: App } = await server.ssrLoadModule('/src/App.vue')
const { session } = await server.ssrLoadModule('/src/auth/session.ts')
const { useMobile } = await server.ssrLoadModule('/src/composables/useMobile.ts')
const { createAppRouter } = await server.ssrLoadModule('/src/router/index.ts')

test('应用入口允许屏幕延伸至安全区，保留设备宽度与默认缩放', async () => {
  const source = await readFile(new URL('../index.html', import.meta.url), 'utf8')
  const html = await server.transformIndexHtml('/', source)
  const viewports = [...html.matchAll(/<meta\b[^>]*\bname="viewport"[^>]*>/g)]
  assert.equal(viewports.length, 1)
  const content = viewports[0][0].match(/content="([^"]+)"/)[1]
  const options = Object.fromEntries(content.split(',').map(pair => pair.trim().split('=')))
  assert.equal(options.width, 'device-width')
  assert.equal(Number(options['initial-scale']), 1)
  assert.equal(options['viewport-fit'], 'cover')
})

function screen(t, matches) {
  const queries = new Set()
  globalThis.window = {
    matchMedia(query) {
      assert.equal(query, '(max-width: 768px)')
      const media = Object.assign(new EventTarget(), { matches })
      queries.add(media)
      return media
    },
  }
  session.loaded = true
  t.mock.method(globalThis, 'fetch', async () => Response.json({ count: 0, results: [] }))
  t.after(() => {
    session.user = null
    session.loaded = false
    delete globalThis.window
  })
  return mobile => {
    matches = mobile
    for (const media of queries) {
      media.matches = mobile
      media.dispatchEvent(new Event('change'))
    }
  }
}

async function renderPage(path, router = createAppRouter(createMemoryHistory())) {
  await router.push(path)
  return renderToString(createSSRApp(App).use(router))
}

function navigation(html) {
  const [nav] = html.match(/<nav\b[^>]*aria-label="主导航"[^>]*>.*?<\/nav>/g) ?? []
  assert.ok(nav)
  return [...nav.matchAll(/<a\b([^>]*)>(.*?)<\/a>/g)].map(([, attrs, iconAndText]) => ({
    href: attrs.match(/href="([^"]+)"/)?.[1],
    label: iconAndText.replace(/<[^>]+>/g, ''),
    icon: iconAndText.match(/<path d="([^"]+)"/)?.[1],
    active: attrs.includes('aria-current="page"'),
  }))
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
  for (const mobile of [true, false]) {
    resize(mobile)
    const html = await renderPage('/transactions?page=2')
    const count = mobile ? 4 : 5
    assert.equal(html.match(/aria-label="主导航"/g)?.length, 1)
    assert.equal(html.includes('class="bottom-tabs"'), mobile)
    assert.equal(html.includes('class="topbar__nav"'), !mobile)
    assert.equal(html.includes('href="/analysis"'), !mobile)
    assert.equal(html.match(/aria-current="page"/g)?.length, 1)
    const active = html.match(/<a\b[^>]*aria-current="page"[^>]*>/)?.[0]
    assert.match(active, /href="\/transactions"/)
    assert.match(active, /nav-link--active/)
    assert.equal(navigation(html).length, count)
    assert.equal(html.match(/<svg\b[^>]*viewBox="0 0 24 24"[^>]*stroke="currentColor"[^>]*stroke-width="1.75"/g)?.length, count)
    assert.match(html, /aria-label="fixture_user"/)
  }
})

test('窄屏下登录页、运维页和会话失效时都不显示站点导航', async t => {
  screen(t, true)
  session.user = { id: 1, username: 'fixture_user' }
  assert.doesNotMatch(await renderPage('/status'), /class="topbar"|aria-label="主导航"/)
  session.user = null
  assert.doesNotMatch(await renderPage('/login'), /<header|<nav/)
  assert.doesNotMatch(await renderPage('/'), /<header|<nav/)
})

const desktop = [['总览', '/'], ['交易', '/transactions'], ['定投', '/sips'], ['分析', '/analysis'], ['设置', '/settings']]
const mobile = [['总览', '/'], ['交易', '/transactions'], ['定投', '/sips'], ['设置', '/settings']]

test('生产路由的一级入口名称、顺序与图标一致，分析直达时仅桌面有选中项', async t => {
  const resize = screen(t, false)
  session.user = { id: 1, username: 'fixture_user' }
  const icons = new Map()
  for (const entries of [desktop, mobile]) {
    resize(entries === mobile)
    const router = createAppRouter(createMemoryHistory())
    for (const [, path] of desktop) {
      const html = await renderPage(path, router)
      assert.equal(router.currentRoute.value.path, path)
      if (path === '/analysis') assert.match(html, /分析功能将在后续版本上线/)
      const links = navigation(html)
      assert.deepEqual(links.map(link => [link.label, link.href]), entries)
      for (const link of links) {
        assert.equal(link.active, link.href === path)
        assert.ok(link.icon)
        if (icons.has(link.href)) assert.equal(link.icon, icons.get(link.href))
        icons.set(link.href, link.icon)
      }
    }
  }
})

test('未登录直达分析页，登录后恢复原地址，详情下钻不误选一级入口', async t => {
  const resize = screen(t, true)
  const router = createAppRouter(createMemoryHistory())
  const target = '/analysis?range=year#chart'
  await router.push(target)
  assert.equal(router.currentRoute.value.name, 'login')
  assert.equal(router.currentRoute.value.query.redirect, target)
  session.user = { id: 1, username: 'fixture_user' }
  const analysis = await renderPage(router.currentRoute.value.query.redirect, router)
  assert.equal(router.currentRoute.value.fullPath, target)
  assert.match(analysis, /分析功能将在后续版本上线/)
  assert.ok(navigation(analysis).every(link => !link.active))
  for (const entries of [mobile, desktop]) {
    resize(entries === mobile)
    for (const path of ['/assets/000001', '/assets?code=A%2FB']) {
      const html = await renderPage(path, router)
      assert.equal(router.currentRoute.value.name, 'asset-detail')
      assert.match(html, /detail__back/)
      const links = navigation(html)
      assert.deepEqual(links.map(link => [link.label, link.href]), entries)
      assert.ok(links.every(link => !link.active))
    }
  }
})

test('跨一级页面从顶部进入，同页操作和前后退保留原滚动恢复逻辑', () => {
  const router = createAppRouter(createMemoryHistory())
  const position = router.options.scrollBehavior
  const saved = { left: 0, top: 202 }
  for (const [, path] of desktop) {
    const to = router.resolve(path)
    const from = router.resolve(path === '/transactions' ? '/settings' : '/transactions')
    assert.deepEqual(position(to, from, null), { top: 0 })
    assert.equal(position(router.resolve(path + '?page=2'), to, null), false)
    // 总览与交易由列表组件在异步数据就绪后自行恢复。
    assert.deepEqual(position(to, from, saved), ['/', '/transactions'].includes(path) ? false : saved)
  }
})
