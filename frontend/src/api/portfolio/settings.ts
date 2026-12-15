import { request } from '../client'
import type { FxRate, Paginated, UserSettings } from '@/types/portfolio'

export function fetchSettings(): Promise<UserSettings> {
  return request('/portfolio/settings/')
}

export function updateSettings(
  data: { price_sync_enabled: boolean; fx_sync_enabled?: boolean }
      | { price_sync_enabled?: boolean; fx_sync_enabled: boolean },
): Promise<UserSettings> {
  return request('/portfolio/settings/', { method: 'PATCH', body: JSON.stringify(data) })
}

export function fetchFxRates(
  params: Partial<Pick<FxRate, 'base' | 'quote'>> & { page?: string; page_size?: string } = {},
): Promise<Paginated<FxRate>> {
  const query = new URLSearchParams(params).toString()
  return request('/portfolio/fx-rates/' + (query ? '?' + query : ''))
}

export async function createFxRate(data: Omit<FxRate, 'source'>): Promise<void> {
  await request('/portfolio/fx-rates/', { method: 'POST', body: JSON.stringify(data) })
}

export function deleteFxRate({ date, base, quote }: Pick<FxRate, 'date' | 'base' | 'quote'>): Promise<void> {
  const query = new URLSearchParams({ date, base, quote })
  return request(`/portfolio/fx-rates/?${query}`, { method: 'DELETE' })
}
