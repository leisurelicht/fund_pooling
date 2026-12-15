import { request } from '../client'
import type { UserSettings } from '@/types/portfolio'

export function fetchSettings(): Promise<UserSettings> {
  return request('/portfolio/settings/')
}

export function updateSettings(
  data: { price_sync_enabled: boolean; fx_sync_enabled?: boolean }
      | { price_sync_enabled?: boolean; fx_sync_enabled: boolean },
): Promise<UserSettings> {
  return request('/portfolio/settings/', { method: 'PATCH', body: JSON.stringify(data) })
}
