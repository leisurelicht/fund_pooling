import { requestRaw } from './client'
import { ledgerRequest } from './ledger'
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
} from '@/types/transactions'

export async function fetchTransactions(
  params: Record<string, string> = {},
): Promise<TransactionsResponse> {
  const qs = new URLSearchParams(params).toString()
  return ledgerRequest(`/transactions/${qs ? '?' + qs : ''}`)
}

export const PENDING_PAGE_SIZE = 5

export function fetchPending(params: Record<string, string> = {}): Promise<TransactionsResponse> {
  return fetchTransactions({ page_size: String(PENDING_PAGE_SIZE), ...params, status: 'pending' })
}

export function fetchHoldingOptions(date: string): Promise<HoldingOption[]> {
  const params = new URLSearchParams({ trade_date: date })
  return ledgerRequest(`/transactions/holding-options/?${params}`)
}

export function fetchEntryRate(currency: string, day: string): Promise<{ fx_rate: string | null }> {
  const params = new URLSearchParams({ currency, trade_date: day })
  return ledgerRequest(`/transactions/entry-rate/?${params}`)
}

export function createTransaction(payload: TransactionInput): Promise<Transaction> {
  return ledgerRequest('/transactions/', { method: 'POST', body: JSON.stringify(payload) })
}

export function confirmTransaction(id: number, payload: ConfirmationInput): Promise<ConfirmationResult> {
  return ledgerRequest(`/transactions/${id}/confirm/`, { method: 'POST', body: JSON.stringify(payload) })
}

export function fetchTransaction(id: number): Promise<TransactionReceipt> {
  return ledgerRequest(`/transactions/${id}/`)
}

export function updateTransaction(id: number, data: TransactionUpdate, version: string): Promise<TransactionReceipt> {
  return ledgerRequest(`/transactions/${id}/`, {
    method: 'PATCH', body: JSON.stringify(data),
    headers: { 'X-Transaction-Version': version },
  })
}

export function deleteTransaction(id: number, version: string): Promise<DeletionReceipt> {
  return ledgerRequest(`/transactions/${id}/`, {
    method: 'DELETE',
    headers: { 'X-Transaction-Version': version, Prefer: 'return=representation' },
  })
}

export function estimateConfirmation(id: number, day: string): Promise<{ expected_confirm_date: string | null }> {
  const query = new URLSearchParams({ effective_application_date: day })
  return ledgerRequest(`/transactions/${id}/confirm/?${query}`)
}

export function voidTransaction(id: number, version: string): Promise<ConfirmationResult | ConfirmationResult[]> {
  return ledgerRequest(`/transactions/${id}/void/`, { method: 'POST', body: JSON.stringify({ version }) })
}

export function restoreTransaction(id: number, payload: RestoreInput): Promise<ConfirmationResult> {
  return ledgerRequest(`/transactions/${id}/restore/`, { method: 'POST', body: JSON.stringify(payload) })
}

export function createTransfer(payload: TransferInput): Promise<Transaction[]> {
  return ledgerRequest('/transactions/transfer/', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function exportTransactions(ownerId: number): Promise<Blob> {
  const response = await requestRaw('/transactions/export/', {
    headers: { Accept: 'text/csv, application/json', 'X-User-Id': String(ownerId) }, cache: 'no-store',
  })
  if (response.headers.get('X-User-Id') !== String(ownerId)) {
    throw new Error('当前登录账号已变化，请刷新页面后重新导出。')
  }
  if (response.headers.get('Content-Type')?.split(';')[0]?.trim() !== 'text/csv') {
    throw new Error('未收到 CSV 文件，请重新导出。')
  }
  return response.blob()
}
