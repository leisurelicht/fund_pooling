import type { SyncFailure } from './assets'

export interface UserSettings {
  price_sync_enabled: boolean
  fx_sync_enabled: boolean
  price_synced_at: string | null
  fx_synced_at: string | null
  last_sync_failures: SyncFailure[]
}

export interface FxRate {
  date: string
  base: string
  quote: 'CNY'
  rate: string
  source: 'manual' | 'auto'
}

/** 预览与实际删除按相同范围统计，清空完成后以服务端回执为准。 */
export interface ClearResult {
  user_id: number
  transactions: number
  sip_plans: number
  channels: number
  snapshots: number
  settings: number
  redemption_receipts: number
  redemption_cancellations: number
  sip_status_changes: number
  sip_reconciliations: number
  sip_slot_occupancies: number
  sip_schedule_windows: number
  sip_missing_rates: number
  snapshot_price_dependencies: number
  snapshot_fx_dependencies: number
}
