import type { PricePoint } from '@/types/portfolio'

export type PriceRange = '1m' | '3m' | '1y' | 'all'

export function priceDateRange(range: PriceRange, now = new Date()): { from: string; to: string } {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(now)
  const values = Object.fromEntries(parts.map(({ type, value }) => [type, value]))
  const to = `${values.year}-${values.month}-${values.day}`
  if (range === 'all') return { from: '0001-01-01', to }

  const days = range === '1m' ? 29 : range === '3m' ? 89 : 364
  const start = new Date(`${to}T00:00:00Z`)
  start.setUTCDate(start.getUTCDate() - days)
  return { from: start.toISOString().slice(0, 10), to }
}

export interface ChartGeometry {
  path: string
  min: number
  max: number
  dates: [string, string, string]
}

export function chartGeometry(points: PricePoint[]): ChartGeometry | null {
  if (!points.length) return null
  const values = points.map(point => Number(point.price)).filter(Number.isFinite)
  if (!values.length) return null

  let min = Math.min(...values)
  let max = Math.max(...values)
  if (min === max) {
    const padding = Math.abs(min) * 0.05 || 0.01
    min = Math.max(0, min - padding)
    max += padding
  } else {
    const padding = (max - min) * 0.08
    min = Math.max(0, min - padding)
    max += padding
  }

  const left = 56
  const right = 704
  const top = 18
  const bottom = 232
  const step = points.length > 1 ? (right - left) / (points.length - 1) : 0
  const path = points.map((point, index) => {
    const value = Number(point.price)
    const x = left + index * step
    const y = bottom - ((value - min) / (max - min)) * (bottom - top)
    return `${index ? 'L' : 'M'}${x.toFixed(2)},${y.toFixed(2)}`
  }).join(' ')
  const dates: [string, string, string] = [
    points[0].date,
    points[Math.floor((points.length - 1) / 2)].date,
    points[points.length - 1].date,
  ]
  return { path, min, max, dates }
}

export function formatAxisPrice(value: number): string {
  return value.toLocaleString('zh-CN', { maximumFractionDigits: 4 })
}
