import { session } from '@/auth/session'
import { request } from './client'

/** Capture the open book before any asynchronous CSRF request or change in another tab. */
export function ledgerRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  if (session.user) headers.set('X-User-Id', String(session.user.id))
  return request<T>(path, { ...init, headers })
}
