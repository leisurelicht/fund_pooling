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
