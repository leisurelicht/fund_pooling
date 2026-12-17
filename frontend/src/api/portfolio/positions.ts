import { ledgerRequest } from '../ledger'
import type { PositionsResponse, Summary } from '@/types/portfolio'

export async function fetchSummary(): Promise<Summary> {
  return ledgerRequest('/portfolio/summary/')
}

export async function fetchPositions(
  params: Record<string, string> = {},
): Promise<PositionsResponse> {
  const qs = new URLSearchParams(params).toString()
  return ledgerRequest(`/portfolio/positions/${qs ? '?' + qs : ''}`)
}
