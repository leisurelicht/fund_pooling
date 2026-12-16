import { request } from '../client'
import { requiresCodeQuery } from '@/router/assetDetail'
import type { Paginated } from '@/types/pagination'
import type { Asset, AssetDetail, AssetPrice, ChartPriceKind, PricePoint, SyncResult } from '@/types/portfolio'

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

function pricesUrl(code: string, params: Record<string, string> = {}) {
  if (requiresCodeQuery(code)) return `/portfolio/asset-detail/prices/?${new URLSearchParams({ code, ...params })}`
  const query = new URLSearchParams(params)
  return `/portfolio/assets/${encodeURIComponent(code)}/prices/${query.size ? '?' + query : ''}`
}

export async function fetchAssetPrices(
  code: string, params: { kind: ChartPriceKind; from: string; to: string },
): Promise<PricePoint[]> {
  return request(pricesUrl(code, params))
}

export function fetchAssetPriceList(code: string, params: { from: string; to: string }): Promise<AssetPrice[]> {
  return request(`/portfolio/asset-detail/price-list/?${new URLSearchParams({ code, ...params })}`)
}

export function createAssetPrice(code: string, body: Omit<AssetPrice, 'source'>): Promise<AssetPrice> {
  return request(pricesUrl(code), { method: 'POST', body: JSON.stringify(body) })
}

export function deleteAssetPrice(code: string, { date, kind }: Pick<AssetPrice, 'date' | 'kind'>): Promise<void> {
  return request(pricesUrl(code, { date, kind }), { method: 'DELETE' })
}
