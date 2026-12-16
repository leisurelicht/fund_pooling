import type { PricePoint } from '@/types/marketData'

export function priceSeries(points: PricePoint[]) {
  const first = points[0]
  const last = points[points.length - 1]
  if (!first || !last) return null

  // The API returns 12-digit decimals with four fractional places. Integer ticks
  // stay distinct even when the entire series differs by just 0.0001.
  const units = points.map(point => Math.round(Number(point.price) * 10_000))
  let low = Infinity
  let high = -Infinity
  for (const value of units) {
    low = Math.min(low, value)
    high = Math.max(high, value)
  }
  const span = high - low
  const start = Date.parse(first.date)
  const duration = Date.parse(last.date) - start
  const x = (date: string) => duration ? 100 * (Date.parse(date) - start) / duration : 50
  const y = (value: number) => span ? 100 * (high - value) / span : 50
  const steps = Math.min(4, span)
  const ticks = Array.from({ length: steps + 1 }, (_, i) => {
    const value = high - Math.round(i * span / (steps || 1))
    return { label: (value / 10_000).toFixed(4), y: y(value) }
  })
  return {
    ticks, first, last,
    line: units.map((value, i) => `${x(points[i]!.date)},${y(value)}`).join(' '),
  }
}
