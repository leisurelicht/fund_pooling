import type { ChartPriceKind } from '@/types/marketData'

export interface SyncFailure {
  code: string
  kind: ChartPriceKind | 'fx'
  date: string
  reason: string
}

export interface QuoteSyncState {
  has_price_targets: boolean
  price_synced_at: string | null
  fx_synced_at: string | null
  last_sync_failures: SyncFailure[]
}

export interface QuoteSyncResult {
  price: {
    success: number
    failed: number
    failures: SyncFailure[]
  }
  fx: { success: number; failed: number }
  as_of: string
}
