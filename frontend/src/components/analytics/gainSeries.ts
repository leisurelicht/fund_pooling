import type { GainPoint } from '@/types/analytics'
import { fixedDecimal } from '@/utils/decimal'
import { money } from '@/utils/numberDisplay'

const dayMs = 86_400_000

function asMoney(cents: bigint) {
  return money(cents < 0 ? '-' + fixedDecimal(-cents, 2) : fixedDecimal(cents, 2))
}

/** 用分计算纵坐标差，保留大额收益之间一分钱的变化。无快照或无估值时断开。 */
export function gainSeries(points: GainPoint[]) {
  const first = points[0]
  const last = points.at(-1)
  if (!first || !last) return null
  const values = points.map(p => p.total_gain === null ? null : BigInt(p.total_gain.replace('.', '')))
  const known = values.filter(v => v !== null)
  if (!known.length) return null
  const low = known.reduce((a, b) => a < b ? a : b)
  const high = known.reduce((a, b) => a > b ? a : b)
  const start = Date.parse(first.date)
  const span = Date.parse(last.date) - start
  const y = (value: bigint) => high === low ? 50 : 100 * Number(high - value) / Number(high - low)
  const steps = Math.min(4, Number(high - low))
  const ticks = Array.from({ length: steps + 1 }, (_, i) => {
    const value = high - BigInt(i) * (high - low) / BigInt(steps || 1)
    return { label: asMoney(value), y: y(value) }
  })
  const markers = points.map((p, index) => {
    const ms = Date.parse(p.date)
    const x = span ? (ms - start) / span * 100 : 50
    const value = values[index] ?? null
    return { x, y: value === null ? null : y(value), ms }
  })
  const segments: string[][] = []
  const singles: number[] = []
  for (const [index, mark] of markers.entries()) {
    if (mark.y === null) continue
    const prev = markers[index - 1]
    const next = markers[index + 1]
    const joint = prev && prev.y !== null && mark.ms - prev.ms === dayMs
    if (!joint) segments.push([])
    segments.at(-1)!.push(`${mark.x},${mark.y}`)
    if (!joint && (!next || next.y === null || next.ms - mark.ms !== dayMs)) singles.push(index)
  }
  const lines = segments.filter(s => s.length > 1).map(s => s.join(' '))
  return { ticks, markers, lines, singles, first, last, zero: low < 0 && high > 0 ? y(0n) : null }
}
