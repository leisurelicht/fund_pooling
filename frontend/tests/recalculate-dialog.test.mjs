import assert from 'node:assert/strict'
import test from 'node:test'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer({ userId: 1 })
const { default: Dialog } = await server.ssrLoadModule('/src/components/settings/RecalculateDialog.vue')
const suggested = { from_date: '2026-11-18', to_date: '2026-11-20' }

async function render(t, { initialRange, run, response } = {}) {
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse('2026-11-20T16:00:01Z') })
  globalThis.document = { cookie: 'csrftoken=test' }
  t.after(() => { delete globalThis.document })
  const calls = []
  t.mock.method(globalThis, 'fetch', (path, { method, body }) => {
    calls.push([method, path, JSON.parse(body)])
    return response
  })
  const html = await renderToString(h({
    ...Dialog,
    async setup(props, ctx) {
      const dialog = Dialog.setup(props, ctx)
      await run?.(dialog)
      return dialog
    },
  }, { initialRange }))
  return { calls, html }
}

test('独立入口按上海日期预填过去 30 天至今天，确认页提醒今日试算且不自动提交', async t => {
  const { html, calls } = await render(t, {
    run(dialog) {
      assert.deepEqual(dialog.range, { from_date: '2026-10-22', to_date: '2026-11-21' })
      dialog.confirming.value = true
    },
  })
  assert.match(html, /2026-10-22 至 2026-11-21，共 31 天/)
  assert.match(html, /补齐缺失日期并覆盖区间内已有的快照/)
  assert.match(html, /后续使用该区间作基准的日收益也会更新/)
  assert.match(html, /上海时间 23:50/)
  assert.match(html, /返回修改.*确认重算/s)
  assert.deepEqual(calls, [])
})

test('含首尾及闰日的 365 天可选，超长、倒序、空值及未来日期均禁止提交', async t => {
  const { calls, html } = await render(t, {
    initialRange: { from_date: '2024-01-01', to_date: '2024-12-30' },
    async run(dialog) {
      assert.equal(dialog.days.value, 365)
      assert.equal(dialog.rangeError.value, '')
      dialog.confirming.value = true
      for (const [from, to, message] of [
        ['2024-01-01', '2024-12-31', /最多包含 365 天/],
        ['2024-02-29', '2024-02-28', /不能早于/],
        ['', '2026-11-18', /请选择/],
        ['2026-11-21', '2026-11-22', /不能晚于今天/],
      ]) {
        dialog.range.from_date = from
        dialog.range.to_date = to
        assert.match(dialog.rangeError.value, message)
        await dialog.submit()
      }
      dialog.confirming.value = false
    },
  })
  assert.match(html, /role="alert"[^>]*>结束日期不能晚于今天/)
  assert.match(html, /type="submit" disabled/)
  assert.deepEqual(calls, [])
})

test('预填区间可调整，二次确认才写入，重复点击只提交一次并逐项展示跳过原因', async t => {
  const { calls, html } = await render(t, {
    initialRange: suggested,
    response: Response.json({
      total: 2, recalculated: ['2026-11-18'],
      skipped: [{ date: '2026-11-19', reason: '该日结算数据超出可计算或存储范围' }],
    }),
    async run(dialog) {
      assert.deepEqual(dialog.range, suggested)
      await dialog.submit()
      dialog.range.to_date = '2026-11-19'
      assert.equal(suggested.to_date, '2026-11-20')
      dialog.confirming.value = true
      const pending = dialog.submit()
      assert.equal(dialog.busy.value, true)
      await Promise.all([pending, dialog.submit()])
      assert.equal(dialog.busy.value, false)
    },
  })
  assert.deepEqual(calls, [
    ['POST', '/api/snapshots/recalculate/', { from_date: '2026-11-18', to_date: '2026-11-19' }],
  ])
  assert.match(html, /共 2 天，重算了 1 天，跳过了 1 天/)
  assert.match(html, /2026-11-19 · 该日结算数据超出可计算或存储范围/)
})

test('提交失败保留所选日期与错误提示，等待用户决定是否重试', async t => {
  const { calls, html } = await render(t, {
    initialRange: suggested,
    response: Response.json({ detail: '暂时无法重算' }, { status: 503 }),
    async run(dialog) {
      dialog.confirming.value = true
      await dialog.submit()
    },
  })
  assert.equal(calls.length, 1)
  assert.match(html, /2026-11-18 至 2026-11-20，共 3 天/)
  assert.match(html, /role="alert"[^>]*>暂时无法重算/)
  assert.match(html, /返回修改.*确认重算/s)
  assert.doesNotMatch(html, /重算中|重算了/)
})
