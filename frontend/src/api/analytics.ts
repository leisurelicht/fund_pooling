import { request } from './client'
import type { PerformanceRange, PerformanceReport } from '@/types/analytics'

function validAmount(value: string | null) {
  return value === null || (typeof value === 'string' && /^-?\d+\.\d{2}$/.test(value))
}

function validDay(value: string) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false
  const day = new Date(value)
  return Number.isFinite(day.getTime()) && day.toISOString().slice(0, 10) === value
}

export async function fetchPerformance(
  range: PerformanceRange, ownerId: number, signal?: AbortSignal,
): Promise<PerformanceReport> {
  const report = await request<PerformanceReport>(`/analytics/performance/?${new URLSearchParams({ range })}`, {
    cache: 'no-store', headers: { 'X-User-Id': String(ownerId) }, signal,
  })
  const validPoints = Array.isArray(report?.points) && report.points.every((p, i, points) =>
    validDay(p?.date) && (!i || points[i - 1]!.date < p.date)
    && validAmount(p.total_gain) && validAmount(p.holding_gain)
    && p.realized_gain !== null && validAmount(p.realized_gain)
    && [p.missing_price, p.missing_fx].every(n => Number.isSafeInteger(n) && n >= 0)
    && typeof p.estimated === 'boolean',
  )
  const validMonths = Array.isArray(report?.months) && report.months.every(row =>
    validDay(row?.start) && validDay(row.end) && row.end >= row.start && validAmount(row.gain)
    && Number.isSafeInteger(row.unavailable_days) && row.unavailable_days >= 0
    && typeof row.estimated === 'boolean',
  )
  if (!validPoints || !validMonths) throw new Error('未收到完整的收益记录')
  return report
}
