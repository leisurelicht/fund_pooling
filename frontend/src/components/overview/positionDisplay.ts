/// <reference lib="es2023.intl" />
import type { ColumnDef } from '@/composables/useColumnSettings'
import type { AssetType, Position } from '@/types/portfolio'

export const missingValue = '—'

const currencyFormatter = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY' })
const feeFormatter = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const shareFormatter = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 4 })
const assetTypes: Record<AssetType, string> = {
  stock: '股票型', mix: '混合型', bond: '债券型', index: '指数型',
  qdii: 'QDII', fof: 'FOF', money: '货币型', other: '其他',
}

export function money(value: string): string {
  // DRF serializes decimals as strings. Intl can group them without losing cents to Number.
  return currencyFormatter.format(value as `${number}`)
}

export function gainClass(value: string | number | null): string {
  const num = Number(value)
  if (num > 0) return 'pt__gain--up'
  if (num < 0) return 'pt__gain--down'
  return ''
}

export function gainText(value: string | null, format: 'signedMoney' | 'pct'): string {
  if (value === null) return missingValue
  const num = Number(value)
  if (num === 0) return format === 'pct' ? '0.00%' : money('0.00')
  const amount = format === 'pct' ? `${value}%` : money(value)
  if (num > 0) return `+${amount} ↑`
  if (num < 0) return `${amount} ↓`
  return amount
}

export function cellValue(row: Position, col: ColumnDef): string {
  if (col.key === 'fee_total') {
    const missing = row.missing_fee_count
    if (row.fee_total === null) return `未提供（${missing} 笔）`
    const known = `${feeFormatter.format(row.fee_total as `${number}`)} ${row.currency === 'CNY' ? '元' : row.currency}`
    return missing ? `已知 ${known}（${missing} 笔未提供）` : known
  }
  if (col.key === 'asset_type') return assetTypes[row.asset_type] || '其他'
  const raw = row[col.key]
  if (raw === null) return missingValue
  const value = String(raw)
  switch (col.format) {
    case 'unitPrice': return row.currency === 'CNY' ? value : `${value} ${row.currency}`
    case 'money': return money(value)
    case 'signedMoney':
    case 'pct': return gainText(value, col.format)
    case 'weight': return `${value}%`
    case 'shares': return shareFormatter.format(value as `${number}`)
    case 'days': return `${value} 天`
    default: return value
  }
}

export function missingReason(row: Position, key: keyof Position): string | undefined {
  if (row[key] !== null) return
  const price = row.latest_price === null
    ? (row.venue === 'exchange' ? '暂无收盘价，点击填写' : '暂无净值，点击填写')
    : undefined
  if (key === 'latest_price') return price
  if (row.market_value !== null) {
    if (key === 'holding_gain_pct') return '剩余持仓成本为零，无法计算持仓收益率'
    if (key === 'cumulative_gain_pct') return '累计投入为零，无法计算自建账起累计收益率'
    if (key === 'weight') return '总市值为零，无法计算占比'
    return
  }
  if (key === 'market_value' || key === 'holding_gain' || key === 'holding_gain_pct'
      || key === 'cumulative_gain_pct' || key === 'weight') {
    const fx = row.valuation_fx_rate === null ? '缺少汇率，去设置页同步' : undefined
    return [price, fx].filter(Boolean).join('；') || undefined
  }
}
