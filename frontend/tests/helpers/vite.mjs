import { after } from 'node:test'
import { createServer } from 'vite'

export async function createTestServer() {
  const server = await createServer({
    server: { middlewareMode: true, watch: null, hmr: false, ws: false },
    optimizeDeps: { noDiscovery: true },
  })
  after(() => server.close())
  return server
}
