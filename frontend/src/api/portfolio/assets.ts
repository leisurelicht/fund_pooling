import { request } from '../client'
import { requiresCodeQuery } from '@/utils/assetCode'
import type { AssetDetail, QuoteSyncState, SyncResult } from '@/types/portfolio'

export function fetchSyncStatus(userId: number): Promise<QuoteSyncState> {
  return request('/portfolio/sync-status/', {
    headers: { 'X-User-Id': String(userId) }, cache: 'no-store',
  })
}

export function syncPrices(userId: number): Promise<SyncResult> {
  return request('/portfolio/assets/sync/', {
    method: 'POST', headers: { 'X-User-Id': String(userId) },
  })
}

export async function fetchAssetDetail(code: string): Promise<AssetDetail> {
  if (requiresCodeQuery(code)) return request(`/portfolio/asset-detail/?${new URLSearchParams({ code })}`)
  return request(`/portfolio/assets/${encodeURIComponent(code)}/`)
}

export { fetchAssetDetail as fetchAsset }
