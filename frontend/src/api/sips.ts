import { ledgerRequest } from './ledger'
import type { SIPCreateRequest, SIPPlan, SIPPlanInput, SIPPlanTerms, SIPPlansResponse } from '@/types/sips'

export interface SipPlanQuery {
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
  return ledgerRequest(`/sips/${qs ? '?' + qs : ''}`)
}

const requests = '/sips/create-requests/'

export function fetchSipCreateRequests(): Promise<SIPCreateRequest[]> {
  return ledgerRequest(requests)
}

export function fetchSipCreateRequest(id: string): Promise<SIPCreateRequest> {
  return ledgerRequest(`${requests}${id}/`)
}

export function registerSipCreate(terms: SIPPlanInput, key: string): Promise<SIPCreateRequest> {
  return ledgerRequest(requests, {
    method: 'POST', body: JSON.stringify(terms), headers: { 'Idempotency-Key': key },
  })
}

export function cancelSipCreate(id: string): Promise<SIPCreateRequest> {
  return ledgerRequest(`${requests}${id}/`, { method: 'DELETE' })
}

export function createSipPlan(requestId: string): Promise<SIPPlan> {
  return ledgerRequest('/sips/', {
    method: 'POST', body: JSON.stringify({ request_id: requestId }),
  })
}

export function updateSipPlan(id: number, changes: Partial<SIPPlanTerms> | Pick<SIPPlan, 'status'>, version: string): Promise<SIPPlan> {
  return ledgerRequest(`/sips/${id}/`, {
    method: 'PATCH', body: JSON.stringify(changes), headers: { 'X-SIP-Plan-Version': version },
  })
}
