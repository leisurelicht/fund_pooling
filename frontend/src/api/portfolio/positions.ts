import { request } from '../client'
import type { PositionsResponse, Summary } from '@/types/portfolio'

export async function fetchSummary(): Promise<Summary> {
  return request('/portfolio/summary/')
}

export async function fetchPositions(
  params: Record<string, string> = {},
): Promise<PositionsResponse> {
  const qs = new URLSearchParams(params).toString()
  return request(`/portfolio/positions/${qs ? '?' + qs : ''}`)
}
