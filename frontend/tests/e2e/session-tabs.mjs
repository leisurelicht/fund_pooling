// 由 Django LiveServerTestCase 启动。地址、账号和密码只来自本次测试的标准输入。
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { chromium } from 'playwright-core'

const { origin, accounts: [first, second], password } = JSON.parse(readFileSync(0, 'utf8'))
const scenario = process.argv[2]
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/)
assert.ok(['broadcast', 'no-broadcast', 'lost-broadcast', 'bootstrap'].includes(scenario))

const button = (page, name) => page.getByRole('button', { name, exact: true })
const username = page => page.locator('[name=username]')
const marker = (page, account) => page.getByText(account.channel, { exact: true })
const operation = request => request.method() + ' ' + new URL(request.url()).pathname

async function login(page, account) {
  await username(page).fill(account.name)
  await page.locator('[name=password]').fill(password)
  await button(page, '登录').click()
  await button(page, account.name).waitFor()
}

async function submit(page, target, expected, status, account) {
  const [response] = await Promise.all([
    page.waitForResponse(r => operation(r.request()) === expected),
    target.click(),
  ])
  assert.equal(response.status(), status, expected)
  assert.equal(response.request().headers()['x-user-id'], String(account.id), expected)
  return response
}

async function logout(page, account) {
  await button(page, account.name).click()
  await submit(page, button(page, '退出登录'), 'POST /api/auth/logout/', 204, account)
  await username(page).waitFor()
}

async function firstBook(context) {
  const page = await context.newPage()
  await page.goto('/settings')
  await login(page, first)
  await marker(page, first).waitFor()
  return page
}

async function newChannel(page, name) {
  await button(page, '+ 添加渠道').click()
  await button(page, '私有渠道').click()
  const input = page.getByLabel('渠道名称')
  assert.equal(await input.inputValue(), '', '新建表单不应沿用上一账号的草稿')
  await input.fill(name)
  return button(page, '创建私有渠道')
}

// 只记录指定标签页后续发出的请求，避免混入新账号或切换之前的成功响应。
function watchRequests(page) {
  const requests = []
  page.on('request', request => {
    if (new URL(request.url()).pathname.startsWith('/api/')) requests.push(request)
  })
  return requests
}

async function assertMismatch(response, label) {
  assert.equal(response?.status(), 403, label)
  const body = await response.json()
  assert.equal(body.code, 'session_user_changed', label)
  assert.ok(!JSON.stringify(body).includes(second.name), label)
}

async function assertStopped(page, requests, expected, owner = first) {
  await page.getByRole('heading', { name: '登录账号已变化' })
    .describe(`${scenario} 中的 ${expected} 应停用旧页面`).waitFor()
  await button(page, '刷新页面').waitFor()
  assert.equal(await page.locator('.app-layout, dialog[open]').count(), 0)
  assert.equal(await marker(page, first).count(), 0)
  assert.equal(await marker(page, second).count(), 0)
  const observed = requests.map(operation)
  assert.ok(observed.includes(expected), `应拦截 ${expected}，实际发出 ${observed}`)
  for (const request of requests) {
    const label = operation(request)
    assert.equal(request.headers()['x-user-id'], String(owner.id), label)
    if (request.method() !== 'GET') assert.ok(request.headers()['x-csrftoken'], label)
    await assertMismatch(await request.response(), label)
  }
}

async function prepareTabs(context) {
  // 第一次拒绝会卸载整个账本，每个动作都需要一张仍绑定甲账号的页面。
  const tabs = []
  async function prepare(expected, control) {
    const page = await context.newPage()
    await page.goto('/settings')
    await marker(page, first).waitFor()
    const target = await control(page)
    await target.waitFor()
    tabs.push({ page, target, expected })
    return page
  }

  const draft = await prepare('POST /api/channels/', page => newChannel(page, '甲的未提交渠道'))
  await prepare('PATCH /api/preferences/', page => page.getByRole('switch', { name: '绿涨红跌' }))
  await prepare('GET /api/transactions/export/', page => button(page, '导出数据'))
  await prepare('POST /api/data-management/clear/', async page => {
    await button(page, '清空所有数据').click()
    await page.getByLabel(/此操作不可恢复/).fill('确认删除')
    return button(page, '清空')
  })
  await prepare('POST /api/snapshots/recalculate/', async page => {
    await button(page, '重算快照').click()
    await button(page, '开始重算').click()
    return button(page, '确认重算')
  })
  for (const [name, path] of [
    ['交易', 'transactions/'], ['定投', 'sips/'],
    ['总览', 'portfolio/positions/'], ['分析', 'analytics/performance/'],
  ]) {
    await prepare('GET /api/' + path, page => page.getByRole('link', { name, exact: true }))
  }
  await prepare('POST /api/auth/logout/', async page => {
    await button(page, first.name).click()
    return button(page, '退出登录')
  })
  return { draft, tabs: tabs.map(tab => ({ ...tab, requests: watchRequests(tab.page) })) }
}

async function verifyCurrentBook(page) {
  // 用乙实际新建的渠道做对照，旧编号不能读取、修改或删除一个确实存在的对象。
  const name = '乙的新渠道'
  const create = await newChannel(page, name)
  const created = await submit(page, create, 'POST /api/channels/', 201, second)
  const path = '/api/channels/' + (await created.json()).id + '/'
  const row = page.getByRole('row').filter({ hasText: name })
  await row.waitFor()

  const { csrfToken } = await (await page.request.get('/api/auth/csrf/')).json()
  for (const [method, url, owner] of [
    ['GET', '/api/channels/'], ['POST', '/api/channels/'], ['POST', '/api/auth/logout/'],
    ['GET', path, first.id], ['PATCH', path, first.id], ['DELETE', path, first.id],
  ]) {
    const headers = { 'X-CSRFToken': csrfToken }
    if (owner !== undefined) headers['X-User-Id'] = String(owner)
    const writesChannel = method === 'PATCH' || (method === 'POST' && url === '/api/channels/')
    const data = writesChannel ? { name: '不应写入', type: 'bank' } : undefined
    const response = await page.request.fetch(url, { method, headers, data })
    await assertMismatch(response, method + ' ' + url)
  }
  await page.reload()
  await button(row, '删除').click()
  await submit(page, button(page, '确认删除'), 'DELETE ' + path, 204, second)
  await row.waitFor({ state: 'detached' })
}

async function switchAccounts(context) {
  const active = await firstBook(context)
  const { tabs, draft } = await prepareTabs(context)
  await logout(active, first)
  if (scenario === 'broadcast') {
    // 不聚焦、不点击，且必须在乙登录之前完成，以免登录通知掩盖退出通知的遗漏。
    await Promise.all(tabs.map(({ page, requests }) => assertStopped(page, requests, 'GET /api/auth/me/')))
  }
  await login(active, second)
  await active.goto('/settings')
  await marker(active, second).waitFor()
  if (scenario !== 'broadcast') {
    for (const { page, target, requests, expected } of tabs) {
      await target.click()
      await assertStopped(page, requests, expected)
    }
  }
  // 旧页面的退出不能影响乙，手动刷新才允许切换，且不能沿用甲的草稿。
  await active.reload()
  await marker(active, second).waitFor()
  for (const { page, expected, requests } of tabs) {
    assert.ok(await button(page, '刷新页面').isVisible(), `${expected} 所在页应保持停用`)
    if (scenario === 'broadcast') {
      assert.deepEqual(requests.map(operation), ['GET /api/auth/me/'], expected)
    }
  }
  await button(draft, '刷新页面').click()
  await marker(draft, second).waitFor()
  assert.equal(await marker(draft, first).count(), 0)
  assert.equal(await draft.locator('dialog[open]').count(), 0)
  await verifyCurrentBook(draft)
  const requests = watchRequests(draft)
  await logout(active, second)
  assert.equal((await active.request.get('/api/auth/me/')).status(), 401)
  if (scenario !== 'broadcast') await button(draft, '导出数据').click()
  const expected = scenario === 'broadcast' ? 'GET /api/auth/me/' : 'GET /api/transactions/export/'
  await assertStopped(draft, requests, expected, second)
}

async function switchDuringBootstrap(context) {
  const loginTab = await context.newPage()
  await loginTab.goto('/login')
  await username(loginTab).waitFor()
  const active = await firstBook(context)
  // 暂停入口脚本，模拟网络慢时 HTML 已属于甲，Vue 初始化前 Cookie 已换成乙。
  const loading = await context.newPage()
  const startup = watchRequests(loading)
  const gate = Promise.withResolvers()
  await loading.route('**/*.js', async route => {
    await gate.promise
    await route.continue()
  })
  await loading.goto('/settings', { waitUntil: 'commit' })
  await loading.locator(`html[data-session-user="${first.id}"]`).waitFor({ state: 'attached' })
  const idle = watchRequests(active)
  try {
    // 从预先打开的登录页直接登录乙，单独验证登录通知，不借助退出通知。
    await login(loginTab, second)
    await assertStopped(active, idle, 'GET /api/auth/me/')
    assert.equal(startup.length, 0)
  } finally {
    gate.resolve()
  }
  await assertStopped(loading, startup, 'GET /api/auth/me/')
  assert.equal(startup.length, 1)
  await logout(loginTab, second)
}

const channel = existsSync(chromium.executablePath()) ? 'chromium' : 'chrome'
const browser = await chromium.launch({ channel })
try {
  const context = await browser.newContext({ baseURL: origin, acceptDownloads: false })
  context.setDefaultTimeout(10_000)
  const errors = []
  context.on('page', page => {
    page.on('pageerror', error => errors.push(error.message))
    page.on('download', download => errors.push('意外下载 ' + download.suggestedFilename()))
  })
  if (scenario === 'no-broadcast') {
    await context.addInitScript(() => {
      Object.defineProperty(window, 'BroadcastChannel', { value: undefined })
    })
  } else if (scenario === 'lost-broadcast') {
    await context.addInitScript(() => { BroadcastChannel.prototype.postMessage = () => {} })
  }
  if (scenario === 'bootstrap') await switchDuringBootstrap(context)
  else await switchAccounts(context)
  assert.deepEqual(errors, [])
  await context.close()
} finally {
  await browser.close()
}
