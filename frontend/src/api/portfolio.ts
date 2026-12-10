import { request } from './client'
import type {
  Asset,
  Channel,
  Paginated,
  PositionTotals,
  Position,
  SIPPlan,
  Summary,
  Transaction,
} from '@/types/portfolio'

// ===================================================================
// 所有接口函数骨架。返回值类型已定，具体实现由后续步骤补。
// 列表接口统一返回 Paginated<T>；持仓额外带 totals。
// ===================================================================

// ---------- 总览 ----------

export async function fetchSummary(): Promise<Summary> {
  // 03-overview 步 1 实现
  return request('/summary/')
}

// ---------- 持仓 ----------

export async function fetchPositions(
  _params: Record<string, string> = {},
): Promise<Paginated<Position> & { totals: PositionTotals }> {
  // 03-overview 步 2 实现
  return request('/positions/')
}

// ---------- 交易 ----------

export async function fetchTransactions(
  _params: Record<string, string> = {},
): Promise<Paginated<Transaction>> {
  // 04-transactions 步 2 实现
  return request('/transactions/')
}

export async function createTransaction(
  _payload: Record<string, unknown>,
): Promise<Transaction> {
  // 04-transactions 步 1 实现
  return request('/transactions/', { method: 'POST', body: JSON.stringify(_payload) })
}

export async function confirmTransaction(
  _id: number,
  _payload: Record<string, string>,
): Promise<Transaction> {
  // 04-transactions 步 3 实现
  return request(`/transactions/${_id}/confirm/`, {
    method: 'POST',
    body: JSON.stringify(_payload),
  })
}

export async function voidTransaction(_id: number): Promise<Transaction> {
  // 04-transactions 步 4 实现
  return request(`/transactions/${_id}/void/`, { method: 'POST' })
}

export async function createTransfer(
  _payload: Record<string, unknown>,
): Promise<Transaction[]> {
  // 04-transactions 步 6 实现
  return request('/transactions/transfer/', {
    method: 'POST',
    body: JSON.stringify(_payload),
  })
}

// ---------- 渠道 ----------

export async function fetchChannels(): Promise<Paginated<Channel>> {
  // 07-settings 步 1 实现
  return request('/channels/')
}

export async function createChannel(
  _payload: Record<string, string>,
): Promise<Channel> {
  return request('/channels/', { method: 'POST', body: JSON.stringify(_payload) })
}

export async function updateChannel(
  _id: number,
  _payload: Record<string, unknown>,
): Promise<Channel> {
  return request(`/channels/${_id}/`, { method: 'PATCH', body: JSON.stringify(_payload) })
}

export async function deleteChannel(_id: number): Promise<void> {
  return request(`/channels/${_id}/`, { method: 'DELETE' })
}

// ---------- 定投 ----------

export async function fetchSipPlans(): Promise<Paginated<SIPPlan>> {
  // 05-sips 步 1 实现
  return request('/sip-plans/')
}

export async function createSipPlan(
  _payload: Record<string, unknown>,
): Promise<SIPPlan> {
  return request('/sip-plans/', { method: 'POST', body: JSON.stringify(_payload) })
}

export async function updateSipPlan(
  _id: number,
  _payload: Record<string, unknown>,
): Promise<SIPPlan> {
  return request(`/sip-plans/${_id}/`, { method: 'PATCH', body: JSON.stringify(_payload) })
}

// ---------- 资产 ----------

export async function searchAssets(q: string): Promise<Paginated<Asset>> {
  const qs = q ? `?q=${encodeURIComponent(q)}` : ''
  return request(`/assets/${qs}`)
}

export async function createAsset(payload: Record<string, unknown>): Promise<Asset> {
  return request('/assets/', { method: 'POST', body: JSON.stringify(payload) })
}

export async function fetchAsset(_code: string): Promise<Asset> {
  // 06-asset-detail 步 1 实现
  return request(`/assets/${_code}/`)
}