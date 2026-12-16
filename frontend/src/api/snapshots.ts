import { request } from './client'
import type { RecalculateResult, SnapshotRange } from '@/types/snapshots'

export function recalculateSnapshots(data: SnapshotRange): Promise<RecalculateResult> {
  return request('/snapshots/recalculate/', {
    method: 'POST',
    body: JSON.stringify(data),
  })
}
