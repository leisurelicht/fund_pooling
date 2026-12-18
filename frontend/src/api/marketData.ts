import { ledgerRequest } from './ledger'
import { requiresCodeQuery } from '@/utils/assetCode'
import type { Asset, AssetPrice, ChartPriceKind, FxRate, PricePoint } from '@/types/marketData'
import type { Paginated } from '@/types/pagination'

export async function searchAssets(q: string, page = 1): Promise<Paginated<Asset>> {
  const params = new URLSearchParams()
  if (q) params.set('q', q)
  if (page > 1) params.set('page', String(page))
  return ledgerRequest(`/market-data/assets/${params.size ? '?' + params : ''}`)
}

export async function createAsset(payload: Omit<Asset, 'status'>): Promise<Asset> {
  return ledgerRequest('/market-data/assets/', { method: 'POST', body: JSON.stringify(payload) })
}

function pricesUrl(code: string, params: Record<string, string> = {}) {
  if (requiresCodeQuery(code)) return `/market-data/prices/?${new URLSearchParams({ code, ...params })}`
  const query = new URLSearchParams(params)
  return `/market-data/assets/${encodeURIComponent(code)}/prices/${query.size ? '?' + query : ''}`
}

export async function fetchAssetPrices(
  code: string, params: { kind: ChartPriceKind; from: string; to: string },
): Promise<PricePoint[]> {
  return ledgerRequest(pricesUrl(code, params))
}

export function fetchAssetPriceList(code: string, params: { from: string; to: string }): Promise<AssetPrice[]> {
  return ledgerRequest(`/market-data/price-list/?${new URLSearchParams({ code, ...params })}`)
}

export function createAssetPrice(code: string, body: Omit<AssetPrice, 'source'>): Promise<AssetPrice> {
  return ledgerRequest(pricesUrl(code), { method: 'POST', body: JSON.stringify(body) })
}

export function deleteAssetPrice(code: string, { date, kind }: Pick<AssetPrice, 'date' | 'kind'>): Promise<void> {
  return ledgerRequest(pricesUrl(code, { date, kind }), { method: 'DELETE' })
}

export function fetchFxRates(
  params: Partial<Pick<FxRate, 'base' | 'quote'>> & { page?: string; page_size?: string } = {},
): Promise<Paginated<FxRate>> {
  const query = new URLSearchParams(params).toString()
  return ledgerRequest('/market-data/fx-rates/' + (query ? '?' + query : ''))
}

export async function createFxRate(data: Omit<FxRate, 'source'>): Promise<void> {
  await ledgerRequest('/market-data/fx-rates/', { method: 'POST', body: JSON.stringify(data) })
}

export function deleteFxRate({ date, base, quote }: Pick<FxRate, 'date' | 'base' | 'quote'>): Promise<void> {
  const query = new URLSearchParams({ date, base, quote })
  return ledgerRequest(`/market-data/fx-rates/?${query}`, { method: 'DELETE' })
}
