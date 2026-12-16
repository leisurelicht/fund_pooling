import { request } from '../client'
import type { ClearResult } from '@/types/portfolio'

export function fetchDataStats(): Promise<ClearResult> {
  return request('/portfolio/data/stats/', { cache: 'no-store' })
}

export function clearData(data: { confirm_text: string; user_id: number }): Promise<ClearResult> {
  return request('/portfolio/data/clear/', { method: 'POST', body: JSON.stringify(data) })
}
