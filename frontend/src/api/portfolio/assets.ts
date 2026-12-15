import { request } from '../client'
import { requiresCodeQuery } from '@/router/assetDetail'
import type { Asset, AssetDetail, ChartPriceKind, Paginated, PricePoint, SyncResult } from '@/types/portfolio'

export async function searchAssets(q: string, page = 1): Promise<Paginated<Asset>> {
  const params = new URLSearchParams()
  if (q) params.set('q', q)
  if (page > 1) params.set('page', String(page))
  return request(`/portfolio/assets/${params.size ? '?' + params : ''}`)
}

export async function createAsset(payload: Record<string, unknown>): Promise<Asset> {
  return request('/portfolio/assets/', { method: 'POST', body: JSON.stringify(payload) })
}

export async function syncPrices(): Promise<SyncResult> {
  return request('/portfolio/assets/sync/', { method: 'POST' })
}

export async function fetchAssetDetail(code: string): Promise<AssetDetail> {
  if (requiresCodeQuery(code)) return request(`/portfolio/asset-detail/?${new URLSearchParams({ code })}`)
  return request(`/portfolio/assets/${encodeURIComponent(code)}/`)
}

export { fetchAssetDetail as fetchAsset }

export async function fetchAssetPrices(
  code: string, params: { kind: ChartPriceKind; from: string; to: string },
): Promise<PricePoint[]> {
  if (requiresCodeQuery(code)) return request(`/portfolio/asset-detail/prices/?${new URLSearchParams({ code, ...params })}`)
  return request(`/portfolio/assets/${encodeURIComponent(code)}/prices/?${new URLSearchParams(params)}`)
}
