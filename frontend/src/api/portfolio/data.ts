import { request, requestRaw } from '../client'
import type { ClearResult } from '@/types/portfolio'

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
