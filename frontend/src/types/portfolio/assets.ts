import type { Asset, AssetPrice, ChartPriceKind, PriceKind } from '@/types/marketData'
import type { Position } from './positions'
import type { RecentTransaction } from '@/types/transactions'

export interface AssetTotals {
  shares: string
  remaining_cost: string | null
  market_value: string | null
  holding_gain: string | null
  holding_gain_pct: string | null
  total_gain: string | null
  cumulative_gain_pct: string | null
  missing_price: number
  missing_fx: number
}

export interface AssetDetail extends Asset {
  manager: string
  risk_level: string
  prices: Record<PriceKind, AssetPrice[]>
  holdings: (Position & { channel_id: number; channel_name: string })[] | null
  totals: AssetTotals | null
  recent_transactions: RecentTransaction[]
  annualized_return: string | null
}

export interface SyncFailure {
  code: string
  kind: ChartPriceKind | 'fx'
  date: string
  reason: string
}

export interface QuoteSyncState {
  price_synced_at: string | null
  fx_synced_at: string | null
  last_sync_failures: SyncFailure[]
}

export interface SyncResult {
  price: {
    success: number
    failed: number
    failures: SyncFailure[]
  }
  fx: { success: number; failed: number }
  as_of: string
}
