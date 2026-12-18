/** 预览与实际清空回执都必须包含完整的主表、关联表计数。 */
export const countKeys = [
  'transactions', 'sip_plans', 'sip_create_requests', 'channels', 'snapshots', 'sync_states',
  'redemption_receipts', 'redemption_cancellations', 'transaction_status_changes',
  'sip_reconciliations', 'sip_slot_occupancies', 'sip_schedule_windows', 'sip_missing_rates',
  'snapshot_price_dependencies', 'snapshot_fx_dependencies', 'snapshot_quote_uses', 'snapshot_rebuilds',
] as const

export type LedgerCounts = { user_id: number } & Record<typeof countKeys[number], number>
