import { ledgerRequest } from './ledger'
import type { QuoteSyncResult, QuoteSyncState, SyncFailure } from '@/types/quoteSync'

function validTime(value: string | null) {
  return value === null || (typeof value === 'string' && Number.isFinite(Date.parse(value)))
}

function validFailures(items: SyncFailure[]) {
  return Array.isArray(items) && items.every(item =>
    typeof item?.code === 'string' && ['nav', 'close', 'fx'].includes(item.kind)
    && typeof item.date === 'string' && typeof item.reason === 'string',
  )
}

export async function fetchSyncStatus(userId: number): Promise<QuoteSyncState> {
  const state = await ledgerRequest<QuoteSyncState>('/quote-sync/status/', {
    ownerId: userId,
  })
  if (!state || typeof state.has_price_targets !== 'boolean'
    || !validTime(state.price_synced_at) || !validTime(state.fx_synced_at)
    || !validFailures(state.last_sync_failures)) {
    throw new Error('未收到完整的同步状态')
  }
  return state
}

export async function syncQuotes(userId: number): Promise<QuoteSyncResult> {
  const result = await ledgerRequest<QuoteSyncResult>('/quote-sync/', {
    method: 'POST', ownerId: userId,
  })
  // 写入可能已完成。缺少回执时交给设置页读取状态，避免重发任务。
  const counts = [result?.price?.success, result?.price?.failed, result?.fx?.success, result?.fx?.failed]
  if (!counts.every(n => Number.isSafeInteger(n) && n >= 0)
    || !result.as_of || !validTime(result.as_of) || !validFailures(result.price.failures)) {
    throw new Error('未收到完整的同步结果')
  }
  return result
}
