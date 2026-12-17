import type { Asset, AssetPrice, PriceKind } from '@/types/marketData'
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
