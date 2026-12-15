export interface SnapshotRange {
  from_date: string
  to_date: string
}

export interface RecalculateResult {
  recalculated: string[]
  skipped: { date: string; reason: string }[]
  total: number
}
