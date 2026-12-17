import { ledgerRequest } from '../ledger'
import { requiresCodeQuery } from '@/utils/assetCode'
import type { AssetDetail } from '@/types/portfolio'

export async function fetchAssetDetail(code: string): Promise<AssetDetail> {
  if (requiresCodeQuery(code)) return ledgerRequest(`/portfolio/asset-detail/?${new URLSearchParams({ code })}`)
  return ledgerRequest(`/portfolio/assets/${encodeURIComponent(code)}/`)
}
