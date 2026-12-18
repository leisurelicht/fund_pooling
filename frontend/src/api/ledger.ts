import { session } from '@/auth/state'
import { ApiError, request, requestRaw } from './client'

const ownerHeader = 'X-User-Id'
type LedgerRequestInit = RequestInit & { ownerId?: number }

/** 在异步获取 CSRF 前固定页面账号。已绑定账本的操作沿用发起时的编号。 */
async function forPage<T>(
  { ownerId = session.user?.id, ...init }: LedgerRequestInit,
  send: (options: RequestInit) => Promise<T>,
): Promise<T> {
  const owner = session.user
  if (session.changed || !ownerId || ownerId < 1 || !Number.isSafeInteger(ownerId)) {
    throw new ApiError(403, '无法确认当前账号，请刷新页面')
  }
  const headers = new Headers(init.headers)
  headers.set(ownerHeader, String(ownerId))
  try {
    const result = await send({ ...init, headers, cache: 'no-store' })
    if (session.changed || session.user !== owner || (owner && owner.id !== ownerId)) {
      throw new ApiError(403, '登录账号已变化，请刷新页面')
    }
    return result
  } catch (error) {
    // 只锁住发起请求的旧页面。迟到的拒绝、普通 403 和 CSRF 失败都不能清除其他会话。
    if (error instanceof ApiError && error.status === 403
      && (error.data as { code?: string } | null)?.code === 'session_user_changed'
      && session.user === owner && (!owner || owner.id === ownerId)) {
      session.changed = true
      session.user = null
    }
    throw error
  }
}

export function ledgerRequest<T>(path: string, init: LedgerRequestInit = {}): Promise<T> {
  return forPage(init, options => request<T>(path, options))
}

/** 下载还需核对服务端返回的账本编号，避免保存其他账号的文件。 */
export async function ledgerDownload(
  path: string, init: RequestInit & { ownerId: number },
): Promise<Response> {
  const expected = String(init.ownerId)
  const response = await forPage(init, options => requestRaw(path, options))
  if (response.headers.get(ownerHeader) !== expected) {
    throw new Error('当前登录账号已变化，请刷新页面后重新导出。')
  }
  return response
}
