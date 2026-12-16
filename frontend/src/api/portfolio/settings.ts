import { request, requestRaw } from '../client'
import type { Paginated } from '@/types/pagination'
import type { ClearResult, FxRate, UserSettings } from '@/types/portfolio'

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

export async function exportTransactions(ownerId?: number): Promise<Blob> {
  const response = await requestRaw('/portfolio/export/transactions/', {
    headers: { Accept: 'text/csv, application/json' }, cache: 'no-store',
  })
  if (ownerId != null && response.headers.get('X-User-Id') !== String(ownerId)) {
    throw new Error('当前登录账号已变化，请刷新页面后重新导出。')
  }
  if (response.headers.get('Content-Type')?.split(';')[0]?.trim() !== 'text/csv') {
    throw new Error('未收到 CSV 文件，请重新导出。')
  }
  return response.blob()
}

export function fetchDataStats(): Promise<ClearResult> {
  return request('/portfolio/data/stats/', { cache: 'no-store' })
}

export function clearData(data: { confirm_text: string; user_id: number }): Promise<ClearResult> {
  return request('/portfolio/data/clear/', { method: 'POST', body: JSON.stringify(data) })
}
