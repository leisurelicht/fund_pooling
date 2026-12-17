import { ledgerRequest } from './ledger'
import type { RecalculateResult, SnapshotRange, SnapshotRebuildStatus } from '@/types/snapshots'

export function fetchSnapshotRebuild(signal?: AbortSignal): Promise<SnapshotRebuildStatus> {
  return ledgerRequest('/snapshots/rebuild-status/', { signal, cache: 'no-store' })
}

export function recalculateSnapshots(data: SnapshotRange): Promise<RecalculateResult> {
  return ledgerRequest('/snapshots/recalculate/', {
    method: 'POST',
    body: JSON.stringify(data),
  })
}
