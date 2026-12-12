import assert from 'node:assert/strict'
import test from 'node:test'
import { pendingCreate, rememberCreate } from '../src/components/sips/createRecovery.ts'

test('未确认的创建请求按用户和浏览器标签页保存，核对后清除', async () => {
  const values = new Map()
  const storage = { getItem: key => values.get(key) ?? null, setItem: (k, v) => values.set(k, v), removeItem: k => values.delete(k) }
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: storage })
  const attempt = { key: 'original', payload: { amount: '500.01' }, channelName: '渠道', assetName: '资产', currency: 'USD' }
  try {
    rememberCreate(12, attempt)
    const reloaded = await import('../src/components/sips/createRecovery.ts?after-reload')
    assert.deepEqual(reloaded.pendingCreate(12), attempt)
    assert.equal(reloaded.pendingCreate(13), null)
    reloaded.rememberCreate(12, null)
    assert.equal(reloaded.pendingCreate(12), null)
  } finally {
    delete globalThis.sessionStorage
    rememberCreate(12, null)
  }
})
