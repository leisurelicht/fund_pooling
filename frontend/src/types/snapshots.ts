export interface SnapshotRange {
  from_date: string
  to_date: string
}

export interface SnapshotRebuildStatus {
  status: 'idle' | 'pending' | 'syncing' | 'delayed' | 'failed'
  ranges: SnapshotRange[]
  error: string
  /** Reported when idle, including the opening reference but excluding previews. */
  settled_count?: number
  /** A quote correction can change existing returns without adding a day. */
  history_updated_at?: string | null
}

export interface RecalculateResult {
  recalculated: string[]
  skipped: { date: string; reason: string }[]
  total: number
}
