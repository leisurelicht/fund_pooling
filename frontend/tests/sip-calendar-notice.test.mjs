import assert from 'node:assert/strict'
import test from 'node:test'

test('日历提示仅在当前标签页的同一账本会话保持关闭', async () => {
  const values = new Map()
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  } })
  try {
    const notice = await import('../src/components/sips/calendarNotice.ts')
    notice.setCalendarNoticeDismissed(12)
    const refreshed = await import('../src/components/sips/calendarNotice.ts?reload')
    assert.equal(refreshed.isCalendarNoticeDismissed(12), true)
    assert.equal(refreshed.isCalendarNoticeDismissed(13), false)
    refreshed.setCalendarNoticeDismissed(null)
    assert.equal(refreshed.isCalendarNoticeDismissed(12), false)
    assert.equal(values.size, 0)
  } finally {
    delete globalThis.sessionStorage
  }
})
