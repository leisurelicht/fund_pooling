import { request } from '../client'
import type { SIPPlan, SIPPlanInput, SIPPlanTerms, SIPPlansResponse } from '@/types/portfolio'

export interface SipPlanQuery {
  create_request_id?: string
  locate?: number
  asset_code?: string
  channel_id?: number
  page?: number
  page_size?: number
}

export function fetchSipPlans(query: SipPlanQuery = {}): Promise<SIPPlansResponse> {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined) params.set(key, String(value))
  }
  const qs = params.toString()
  return request(`/portfolio/sip-plans/${qs ? '?' + qs : ''}`)
}

export function createSipPlan(payload: SIPPlanInput, key: string): Promise<SIPPlan> {
  return request('/portfolio/sip-plans/', {
    method: 'POST', body: JSON.stringify(payload), headers: { 'Idempotency-Key': key },
  })
}

export function updateSipPlan(id: number, changes: Partial<SIPPlanTerms> | Pick<SIPPlan, 'status'>, version: string): Promise<SIPPlan> {
  return request(`/portfolio/sip-plans/${id}/`, {
    method: 'PATCH', body: JSON.stringify(changes), headers: { 'X-SIP-Plan-Version': version },
  })
}
