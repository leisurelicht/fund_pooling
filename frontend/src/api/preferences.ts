import { request } from './client'
import type { UserPreferences } from '@/types/preferences'

async function requestPreferences(userId: number, changes?: Partial<UserPreferences>) {
  const response = await request<UserPreferences>('/preferences/', {
    method: changes ? 'PATCH' : 'GET',
    headers: { 'X-User-Id': String(userId) },
    cache: 'no-store',
    body: changes ? JSON.stringify(changes) : undefined,
  })
  // 不完整的回执不能替代确认过的偏好，也不能作为下一次切换开关的依据。
  if (!response || !['system', 'light', 'dark'].includes(response.theme)
    || typeof response.green_up !== 'boolean'
    || typeof response.price_sync_enabled !== 'boolean'
    || typeof response.fx_sync_enabled !== 'boolean') {
    throw new Error('未收到完整的账号偏好')
  }
  return response
}

export function fetchPreferences(userId: number): Promise<UserPreferences> {
  return requestPreferences(userId)
}

export function updatePreferences(
  userId: number, changes: Partial<UserPreferences>,
): Promise<UserPreferences> {
  return requestPreferences(userId, changes)
}
