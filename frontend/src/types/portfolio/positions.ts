import type { Paginated } from '@/types/pagination'
import type { AssetType, Currency } from '@/types/marketData'
import type { Venue } from '@/types/transactions'

export interface Position {
  asset_code: string
  asset_name: string
  asset_type: AssetType
  channel_id: number | null
  channel_name: string | null
  venue: Venue
  currency: Currency
  shares: string
  available_shares: string
  cost_per_share: string | null
  remaining_cost: string
  remaining_cost_original: string
  cost_fx_rate: string | null
  latest_price: string | null
  price_date: string | null
  valuation_fx_rate: string | null
  valuation_fx_date: string | null
  market_value: string | null
  market_value_original: string | null
  holding_gain: string | null
  holding_gain_pct: string | null
  cumulative_gain_pct: string | null
  realized_gain: string
  holding_days: number
  weight: string | null
  fee_total: string | null
  missing_fee_count: number
}

export interface PositionTotals {
  count: number
  market_value: string
  remaining_cost: string
  holding_gain: string
  holding_gain_pct: string | null
  realized_gain: string
  missing_price: number
  missing_fx: number
}

export interface ChannelSubtotal {
  channel_id: number
  channel_name: string
  subtotal: PositionTotals
}

export type PositionEmptyReason =
  | 'closed_hidden' | 'in_transit' | 'no_settled_shares' | 'no_transactions' | 'no_active_channel'

export interface PositionsResponse extends Paginated<Position> {
  empty_reason?: PositionEmptyReason
  totals: PositionTotals
  channel_groups?: ChannelSubtotal[]
}

export interface Summary {
  calendar_expired: boolean
  total_market_value: string
  daily_gain: string | null
  daily_gain_pct: string | null
  /** 当日涨跌为空的原因（缺价 / 缺汇率 / 转移日 / 无前序快照），有值时前端展示为灰色提示。 */
  daily_gain_reason: string | null
  total_gain: string
  /** 自建账起累计收益率，累计投入成本为零时为空。 */
  total_gain_pct: string | null
  cost_basis: string
  in_transit: string
  holding_days: number
  annualized_return: string | null
  /** 当前持仓实际采用的最新价格日期。 */
  price_as_of: string | null
  /** 当前外币持仓实际采用的最新估值汇率日期。 */
  fx_as_of: string | null
  price_missing: number
  fx_missing: number
}
