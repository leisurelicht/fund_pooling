import assert from 'node:assert/strict'
import test from 'node:test'
import { createMemoryHistory, createRouter } from 'vue-router'
import { assetDetailLocation } from '../src/router/assetDetail.ts'

test('资产地址保留普通代码路径，并使用查询参数保真传递特殊字符', () => {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/assets/:code?', name: 'asset-detail', component: {} }],
  })
  for (const code of ['000001', 'sync', 'BRK.B', '~A_1-2']) {
    assert.equal(router.resolve(assetDetailLocation(code)).href, '/assets/' + code)
  }
  for (const code of ['.', '..', 'A/B', 'A/../B', 'A\nB', 'A\tB', 'A\\B', '%2F', '# ?&+', '份额']) {
    const href = router.resolve(assetDetailLocation(code)).href
    const url = new URL(href, 'https://example.invalid')
    assert.equal(url.pathname, '/assets')
    assert.equal(url.searchParams.get('code'), code)
    assert.equal(router.resolve(url.pathname + url.search).query.code, code)
  }
})
