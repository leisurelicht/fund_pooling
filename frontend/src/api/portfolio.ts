import { request } from './client'
import { requiresCodeQuery } from '@/router/assetDetail'
import type {
  Asset,
  AssetDetail,
  HoldingOption,
  DeletionReceipt,
  TransactionInput,
  TransactionUpdate,
  TransferInput,
  RestoreInput,
  ConfirmationInput,
  ConfirmationResult,
  TransactionReceipt,
  TransactionsResponse,
  Channel,
  Paginated,
  PositionsResponse,
  RecalculateResult,
  SIPPlan,
  SIPPlanInput,
  SIPPlanTerms,
  SIPPlansResponse,
  SnapshotRange,
  Summary,
  SyncResult,
  Transaction,
  AssetPriceKind,
  PricePoint,
} from '@/types/portfolio'

// ===================================================================
// 所有接口函数骨架。返回值类型已定，具体实现由后续步骤补。
// 列表接口统一返回 Paginated<T>。持仓的 totals 和定投的 all_ended 均覆盖全部匹配行。
//
// 路径都带 `/portfolio/` 前缀：request() 拼在 `/api` 后面，
// 后端 portfolio app 挂在 `/api/portfolio/` 下。
// ===================================================================

// ---------- 总览 ----------

export async function fetchSummary(): Promise<Summary> {
  return request('/portfolio/summary/')
}

export function recalculateSnapshots(data: SnapshotRange): Promise<RecalculateResult> {
  return request('/portfolio/snapshots/recalculate/', {
    method: 'POST',
    body: JSON.stringify(data),
  })
}

// ---------- 持仓 ----------

export async function fetchPositions(
  params: Record<string, string> = {},
): Promise<PositionsResponse> {
  const qs = new URLSearchParams(params).toString()
  return request(`/portfolio/positions/${qs ? '?' + qs : ''}`)
}

// ---------- 交易 ----------

export async function fetchTransactions(
  params: Record<string, string> = {},
): Promise<TransactionsResponse> {
  const qs = new URLSearchParams(params).toString()
  return request(`/portfolio/transactions/${qs ? '?' + qs : ''}`)
}

export const PENDING_PAGE_SIZE = 5

export function fetchPending(params: Record<string, string> = {}): Promise<TransactionsResponse> {
  return fetchTransactions({ page_size: String(PENDING_PAGE_SIZE), ...params, status: 'pending' })
}

export function fetchHoldingOptions(date: string): Promise<HoldingOption[]> {
  const params = new URLSearchParams({ trade_date: date })
  return request(`/portfolio/transactions/holding-options/?${params}`)
}

export function fetchEntryRate(currency: string, day: string): Promise<{ fx_rate: string | null }> {
  const params = new URLSearchParams({ currency, trade_date: day })
  return request(`/portfolio/transactions/entry-rate/?${params}`)
}

export function createTransaction(payload: TransactionInput): Promise<Transaction> {
  return request('/portfolio/transactions/', { method: 'POST', body: JSON.stringify(payload) })
}

export function confirmTransaction(id: number, payload: ConfirmationInput = {}): Promise<ConfirmationResult> {
  return request(`/portfolio/transactions/${id}/confirm/`, { method: 'POST', body: JSON.stringify(payload) })
}

export function fetchTransaction(id: number): Promise<TransactionReceipt> {
  return request(`/portfolio/transactions/${id}/`)
}

export function updateTransaction(id: number, data: TransactionUpdate, version?: string): Promise<TransactionReceipt> {
  return request(`/portfolio/transactions/${id}/`, {
    method: 'PATCH', body: JSON.stringify(data),
    headers: version ? { 'X-Transaction-Version': version } : undefined,
  })
}

export function deleteTransaction(id: number, version?: string): Promise<void>
export function deleteTransaction(id: number, version: string, withReceipt: true): Promise<DeletionReceipt>
export function deleteTransaction(id: number, version?: string, withReceipt = false): Promise<void | DeletionReceipt> {
  const headers = new Headers()
  if (version) headers.set('X-Transaction-Version', version)
  if (withReceipt) headers.set('Prefer', 'return=representation')
  return request(`/portfolio/transactions/${id}/`, { method: 'DELETE', headers })
}

export function estimateConfirmation(id: number, day: string): Promise<{ expected_confirm_date: string | null }> {
  const query = new URLSearchParams({ effective_application_date: day })
  return request(`/portfolio/transactions/${id}/confirm/?${query}`)
}

export function voidTransaction(id: number, version?: string): Promise<Transaction | Transaction[]> {
  return request(`/portfolio/transactions/${id}/void/`, { method: 'POST', body: JSON.stringify({ version }) })
}

export function restoreTransaction(id: number, payload: RestoreInput): Promise<Transaction> {
  return request(`/portfolio/transactions/${id}/restore/`, { method: 'POST', body: JSON.stringify(payload) })
}

export function createTransfer(payload: TransferInput): Promise<Transaction[]> {
  return request('/portfolio/transactions/transfer/', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

// ---------- 渠道 ----------

export async function fetchChannels(
  _params: Record<string, string> = {},
): Promise<Paginated<Channel>> {
  const qs = new URLSearchParams(_params).toString()
  return request(`/portfolio/channels/${qs ? '?' + qs : ''}`)
}

export async function createChannel(
  _payload: Record<string, string>,
): Promise<Channel> {
  return request('/portfolio/channels/', { method: 'POST', body: JSON.stringify(_payload) })
}

export async function updateChannel(
  _id: number,
  _payload: Record<string, unknown>,
): Promise<Channel> {
  return request(`/portfolio/channels/${_id}/`, { method: 'PATCH', body: JSON.stringify(_payload) })
}

export async function deleteChannel(_id: number): Promise<void> {
  return request(`/portfolio/channels/${_id}/`, { method: 'DELETE' })
}

// ---------- 定投 ----------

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

// ---------- 资产 ----------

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

export function fetchAssetPrices(
  code: string,
  params: { kind: AssetPriceKind; from: string; to: string },
): Promise<PricePoint[]> {
  const query = new URLSearchParams({ ...params, ...(requiresCodeQuery(code) ? { code } : {}) })
  const path = requiresCodeQuery(code)
    ? `/portfolio/asset-prices/?${query}`
    : `/portfolio/assets/${encodeURIComponent(code)}/prices/?${query}`
  return request(path)
}

export { fetchAssetDetail as fetchAsset }
