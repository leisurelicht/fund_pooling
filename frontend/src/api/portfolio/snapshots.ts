import { request } from '../client'
import type { RecalculateResult, SnapshotRange } from '@/types/portfolio'

export function recalculateSnapshots(data: SnapshotRange): Promise<RecalculateResult> {
  return request('/portfolio/snapshots/recalculate/', {
    method: 'POST',
    body: JSON.stringify(data),
  })
}
