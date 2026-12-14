// 业务类型声明。字段与 /api 返回的 JSON 一一对应。
// 金额 / 份额 / 价格 / 汇率全部是字符串（Decimal），null 表示「无」，不是 0。

export type Venue = 'exchange' | 'otc'
export type Market = 'CN' | 'US'
export type Currency = 'CNY' | 'USD'
export type PriceKind = 'nav' | 'close' | 'iopv'
export type AssetType = 'stock' | 'mix' | 'bond' | 'index' | 'qdii' | 'fof' | 'money' | 'other'

// ---------- 资产 ----------

export interface Asset {
  code: string
  name: string
  type: AssetType
  currency: Currency
  market: Market
  is_listed: boolean
  manager?: string | null
  risk_level?: string | null
  status: 'normal' | 'liquidated' | 'suspended'
}

export interface AssetPrice {
  date: string
  kind: PriceKind
  price: string
  source: 'auto' | 'manual'
}

export interface PricePoint {
  date: string
  price: string
  source: 'auto' | 'manual'
}

export type AssetPriceKind = Extract<PriceKind, 'nav' | 'close'>

// ---------- 交易 ----------

export type TransactionType =
  | 'buy' | 'sell' | 'cash_dividend' | 'reinvest_dividend'
  | 'share_adjustment' | 'opening_balance' | 'transfer_out' | 'transfer_in'

export interface TransactionInput {
  type: Exclude<TransactionType, 'transfer_in' | 'transfer_out'>
  asset_code: string
  channel_id: number
  venue: Venue
  trade_date: string
  amount?: string
  shares?: string
  nav?: string
  fee?: string | null
  fx_rate?: string
  notes?: string | null
  realized_gain?: string
  sip_plan_id?: number
  client_request_id?: string
  effective_application_date?: string
  submitted_at?: string
}

export interface DeletionReceipt {
  id: number
  trade_date: string
  recalculate_ranges: SnapshotRange[]
}

export type LedgerReceipt = Transaction | (DeletionReceipt & { deleted: true })

export interface TransactionUpdate {
  amount?: string | null
  shares?: string | null
  nav?: string | null
  fee?: string | null
  fx_rate?: string
  trade_date?: string
  venue?: Venue
  notes?: string
  effective_application_date?: string | null
}

export interface TransferInput {
  asset_code: string
  from_channel_id: number
  from_venue: Venue
  to_channel_id: number
  to_venue: Venue
  shares: string
  trade_date: string
  fee?: string
  client_request_id?: string
}

export interface Transaction {
  currency: Currency
  effective_application_date?: string | null
  expected_confirm_date?: string | null
  recalculate_ranges?: SnapshotRange[]
  id: number
  asset_code: string
  asset_name: string
  asset_type: AssetType
  channel_id: number
  channel_name: string
  venue: Venue
  type: TransactionType
  trade_date: string
  confirm_date?: string | null
  amount: string | null
  confirmed_amount?: string | null
  net_proceeds?: string | null
  failed_on?: string | null
  fx_rate: string
  shares?: string | null
  nav?: string | null
  fee: string | null
  realized_gain?: string | null
  status: 'pending' | 'confirmed' | 'failed' | 'voided'
  source: 'manual' | 'sip'
  sip_plan_id?: number | null
  transfer_group?: string | null
  notes?: string | null
}

export interface TransactionListRow extends Transaction {
  transfer_cost?: string | null
  version: string
  confirmed_shares: string | null
  remaining_shares: string | null
  cancelled_shares: string | null
  refund_amount: string | null
  restorable_void_id: number | null
}

export interface ConfirmationInput {
  outcome?: 'confirmed' | 'failed' | 'cancel_remainder'
  confirm_date?: string
  effective_application_date?: string | null
  failed_on?: string
  cancelled_on?: string
  confirmed_amount?: string
  shares?: string
  nav?: string
  fee?: string | null
  net_proceeds?: string
  fx_rate?: string
  remainder_action?: 'cancel' | 'defer'
  version?: string
  client_request_id?: string
}

export type ReconciliationChoice = 'original_only' | 'replacement_only' | 'both'

export interface RestoreInput {
  void_id: number
  replacement_id?: number
  original_version?: string
  replacement_version?: string
  client_request_id?: string
  decision?: ReconciliationChoice
}

export interface RestoreConflict {
  original: TransactionListRow
  replacement: TransactionListRow | null
  candidates: TransactionListRow[]
  can_reconcile: boolean
}

export interface TransactionReceipt extends TransactionListRow {
  asset_is_listed: boolean
  status_changes: { id: number; occurred_at: string; previous_status: Transaction['status']; new_status: Transaction['status'] }[]
  reconciliations: { occurred_at: string; decision: string; original_id: number; replacement_id: number }[]
  transfer_partner: TransactionListRow | null
  receipts: {
    id: number; confirm_date: string; shares: string; nav: string; amount: string
    fee: string | null; net_proceeds: string | null; fx_rate: string
    remainder: 'complete' | 'cancel' | 'defer'
  }[]
  remainder_cancellation: { cancelled_on: string; released_shares: string } | null
}

// A receipt recorded before version capture can be replayed after a later outcome.
export type ConfirmationResult = Omit<TransactionReceipt, 'version' | 'asset_is_listed' | 'status_changes' | 'reconciliations' | 'transfer_partner'> & { version: string | null }

export type TransactionsResponse = Paginated<TransactionListRow>

// ---------- 持仓 ----------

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

// ---------- 总览 ----------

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

// ---------- 定投 ----------

export type SipFrequency = 'daily' | 'weekly' | 'biweekly' | 'monthly'

export interface SIPPlansResponse extends Paginated<SIPPlan> {
  page?: number
  /** 上海业务日的中国交易日历已降级为工作日判断。 */
  calendar_expired: boolean
  /** 当前用户匹配筛选的全部计划非空且均为已结束。 */
  all_ended: boolean
  due_plan_count: number
}

export interface SIPPlan {
  id: number
  version: string
  asset_code: string
  asset_name: string
  currency: Currency
  channel_id: number
  channel_name: string
  amount: string
  frequency: SipFrequency
  deduction_day: number | null
  on_non_trading: 'postpone' | 'skip'
  start_date: string
  end_type: 'unlimited' | 'by_count' | 'by_date'
  end_count: number | null
  end_date: string | null
  status: 'active' | 'paused' | 'ended'
  next_deduction_date: string | null
  next_scheduled_date: string | null
  current_postponement: { scheduled: string; execution: string } | null
  total_invested: string
  due_unconfirmed: number
  confirmed_count?: number
  pending_count?: number
  last_skip_reason: string | null
  last_skip_scheduled_date: string | null
  show_last_skip: boolean
}

export type SIPPlanTerms = Pick<SIPPlan,
  'amount' | 'frequency' | 'deduction_day' | 'on_non_trading' | 'end_type' | 'end_count' | 'end_date'
>
export type SIPPlanInput = SIPPlanTerms & Pick<SIPPlan, 'asset_code' | 'channel_id' | 'start_date'>

// ---------- 渠道 ----------

export interface Channel {
  id: number
  name: string
  type: 'third_party' | 'bank' | 'broker' | 'direct'
  is_default: boolean
  is_archived: boolean
}

// ---------- 分页 ----------

export interface Paginated<T> {
  count: number
  next: string | null
  previous: string | null
  results: T[]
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

export type HoldingAction = 'cash_dividend' | 'reinvest_dividend' | 'share_adjustment'

export interface HoldingOption {
  available_shares: string
  asset_code: string
  asset_name: string
  channel_id: number
  channel_name: string
  venue: Venue
  currency: Currency
  valuation_fx_rate: string | null
}

export interface AssetDetailHolding extends Position {
  channel_id: number
  channel_name: string
  /** 未舍入 CNY 累计投入成本，用于跨渠道合并累计收益率。 */
  invested_cost: string
  /** 未舍入 CNY 自建账起累计收益，不含初始持仓的历史已实现收益。 */
  gain_since_open: string
  /** 未舍入的 CNY 剩余成本，汇总时再统一舍入到分。 */
  remaining_cost_unrounded: string
  /** 未舍入的 CNY 市值；价格或汇率缺失时为空。 */
  market_value_unrounded: string | null
  /** 未舍入的 CNY 持仓收益；价格或汇率缺失时为空。 */
  holding_gain_unrounded: string | null
}

export interface AssetDetail extends Asset {
  manager: string
  risk_level: string
  prices: Record<PriceKind, AssetPrice[]>
  holdings: AssetDetailHolding[] | null
  recent_transactions: Transaction[]
  annualized_return: string | null
}

export interface SyncResult {
  price: {
    success: number
    failed: number
    failures: { code: string; kind: string; date: string; reason: string }[]
  }
  fx: { success: number; failed: number }
  as_of: string
}

export interface SnapshotRange {
  from_date: string
  to_date: string
}

export interface RecalculateResult {
  recalculated: string[]
  skipped: { date: string; reason: string }[]
  total: number
}
