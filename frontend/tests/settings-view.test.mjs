import assert from 'node:assert/strict'
import test from 'node:test'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { routeLocationKey, routerKey } from 'vue-router'
import { createTestServer } from './helpers/vite.mjs'

const server = await createTestServer()
const { default: SettingsView } = await server.ssrLoadModule('/src/views/SettingsView.vue')

test('四张设置卡之后仅展示一次提醒文案，不提供操作或焦点入口', async () => {
  const app = createSSRApp(SettingsView)
  app.provide(routerKey, {})
  app.provide(routeLocationKey, { query: {} })
  const html = await renderToString(app)
  const panels = html.split('<section class="panel ').slice(1)
  assert.deepEqual(panels.map(panel => panel.match(/<h3\b[^>]*>([^<]+)<\/h3>/)?.[1]),
    ['渠道管理', '数据源', '数据管理', '外观', '提醒'])
  const reminder = panels.at(-1).split('</section>')[0]
  assert.match(reminder, /<p\b[^>]*>定投扣款提醒将在后续版本上线，暂不提供入口<\/p>/)
  assert.doesNotMatch(reminder, /<(?:a|button|input|select|textarea)\b|tabindex=|role=/)
})
