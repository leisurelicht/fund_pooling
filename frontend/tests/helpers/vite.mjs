import { after, beforeEach } from 'node:test'
import { createServer } from 'vite'

export async function createTestServer({ userId } = {}) {
  const server = await createServer({
    server: { middlewareMode: true, watch: null, hmr: false, ws: false },
    optimizeDeps: { noDiscovery: true },
  })
  after(() => server.close())
  if (userId !== undefined) {
    const { session } = await server.ssrLoadModule('/src/auth/session.ts')
    beforeEach(() => {
      session.user = { id: userId }
      session.loaded = true
      session.changed = false
    })
  }
  return server
}
