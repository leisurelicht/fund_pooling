import { request } from '../client'
import { requiresCodeQuery } from '@/utils/assetCode'
import type { AssetDetail } from '@/types/portfolio'

export async function fetchAssetDetail(code: string): Promise<AssetDetail> {
  if (requiresCodeQuery(code)) return request(`/portfolio/asset-detail/?${new URLSearchParams({ code })}`)
  return request(`/portfolio/assets/${encodeURIComponent(code)}/`)
}
