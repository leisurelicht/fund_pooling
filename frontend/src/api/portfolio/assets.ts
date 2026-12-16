import { request } from '../client'
import { requiresCodeQuery } from '@/utils/assetCode'
import type { AssetDetail, SyncResult } from '@/types/portfolio'

export async function syncPrices(): Promise<SyncResult> {
  return request('/portfolio/assets/sync/', { method: 'POST' })
}

export async function fetchAssetDetail(code: string): Promise<AssetDetail> {
  if (requiresCodeQuery(code)) return request(`/portfolio/asset-detail/?${new URLSearchParams({ code })}`)
  return request(`/portfolio/assets/${encodeURIComponent(code)}/`)
}

export { fetchAssetDetail as fetchAsset }
