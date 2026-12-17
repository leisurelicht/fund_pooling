import assert from 'node:assert/strict'
import test from 'node:test'
import { clearSipState, lastChannel, pendingCreate, rememberChannel, rememberCreate } from '../src/stores/sips.ts'

test('未确认的创建请求按用户和浏览器标签页保存，核对后清除', async () => {
  const values = new Map()
  const storage = { getItem: key => values.get(key) ?? null, setItem: (k, v) => values.set(k, v), removeItem: k => values.delete(k) }
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: storage })
  const attempt = { key: 'original', payload: { amount: '500.01' }, channelName: '渠道', assetName: '资产', currency: 'USD' }
  try {
    rememberCreate(12, attempt)
    const reloaded = await import('../src/stores/sips.ts?after-reload')
    assert.deepEqual(reloaded.pendingCreate(12), attempt)
    assert.equal(reloaded.pendingCreate(13), null)
    reloaded.rememberCreate(12, null)
    assert.equal(reloaded.pendingCreate(12), null)
  } finally {
    delete globalThis.sessionStorage
    rememberCreate(12, null)
  }
})

test('覆盖或删除失败时，旧的会话回执不能覆盖当前页面的创建和清除结果', t => {
  const stored = JSON.stringify({ key: 'old' })
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
    getItem: () => stored,
    setItem() { throw new Error('write failed') },
    removeItem() { throw new Error('remove failed') },
  } })
  t.after(() => {
    delete globalThis.sessionStorage
    rememberCreate(21, null)
    rememberCreate(22, null)
  })

  const attempt = { key: 'new', payload: { amount: '800.00' } }
  assert.equal(pendingCreate(21).key, 'old')
  rememberCreate(21, attempt)
  assert.deepEqual(pendingCreate(21), attempt)
  assert.equal(pendingCreate(22).key, 'old')
  clearSipState(22)
  assert.equal(pendingCreate(22), null)
  assert.deepEqual(pendingCreate(21), attempt)
  rememberCreate(21, null)
  assert.equal(pendingCreate(21), null)
})

test('清空账本只移除对应账号的定投回执与上次渠道', t => {
  const values = new Map()
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  } })
  t.after(() => {
    clearSipState(12)
    clearSipState(13)
    delete globalThis.localStorage
  })
  rememberChannel(12, 121)
  rememberChannel(13, 131)
  rememberCreate(12, { key: 'plan-12' })
  rememberCreate(13, { key: 'plan-13' })
  clearSipState(12)
  assert.equal(lastChannel(12), null)
  assert.equal(pendingCreate(12), null)
  assert.equal(lastChannel(13), 131)
  assert.equal(pendingCreate(13).key, 'plan-13')
})
