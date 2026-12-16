import type { Paginated } from '@/types/pagination'
import type { AssetType, Currency, Venue } from './common'
import type { SnapshotRange } from './snapshots'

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

export interface RecentTransaction extends Transaction {
  confirmed_shares: string | null
  remaining_shares: string | null
  cancelled_shares: string | null
  refund_amount: string | null
}

export interface TransactionListRow extends RecentTransaction {
  transfer_cost?: string | null
  version: string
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
  status_changes: {
    id: number
    occurred_at: string
    previous_status: Transaction['status']
    new_status: Transaction['status']
    replacement_id: number | null
  }[]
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
