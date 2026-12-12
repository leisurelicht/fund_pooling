/// <reference lib="es2023.intl" />
import type { Currency } from '@/types/portfolio'

export const missingValue = '—'

const cny = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY' })
const amount = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const scientific = new Intl.NumberFormat('zh-CN', {
  notation: 'scientific', minimumFractionDigits: 2, maximumFractionDigits: 2,
})
const shares = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 4 })

// Passing DRF's decimal string directly to Intl preserves cents beyond Number's safe range.
export function money(value: string): string {
  return cny.format(value as `${number}`)
}

export function originalMoney(value: string, currency: Currency): string {
  return `${amount.format(value as `${number}`)} ${currency === 'CNY' ? '元' : currency}`
}

export function shareCount(value: string): string {
  return shares.format(value as `${number}`)
}

export function unitPrice(value: string, currency: Currency): string {
  return currency === 'CNY' ? value : `${value} ${currency}`
}

export function annualizedPercent(value: string | null): string {
  if (value === null) return missingValue
  if (Number.isFinite(Number(value))) return `${amount.format(value as `${number}`)}%`
  // A one-day return can exceed the numeric range of Intl's decimal-string formatter.
  // The four fractional digits are below the displayed precision at this magnitude.
  return `${scientific.format(BigInt(value.split('.')[0]!))}%`
}
