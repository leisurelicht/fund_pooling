import { request } from '../client'
import type {
  ConfirmationInput,
  ConfirmationResult,
  DeletionReceipt,
  HoldingOption,
  RestoreInput,
  Transaction,
  TransactionInput,
  TransactionReceipt,
  TransactionsResponse,
  TransactionUpdate,
  TransferInput,
} from '@/types/portfolio'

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
