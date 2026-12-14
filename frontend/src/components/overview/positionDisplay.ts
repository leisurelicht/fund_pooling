import type { ColumnDef } from '@/composables/useColumnSettings'
import type { Position } from '@/types/portfolio'

import { assetTypeLabels } from '../shared/assetTypeLabels.ts'
import { missingValue, money, originalMoney, shareCount, unitPrice } from '../shared/numberDisplay.ts'
export { missingValue, money } from '../shared/numberDisplay.ts'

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
    const known = originalMoney(row.fee_total, row.currency)
    return missing ? `已知 ${known}（${missing} 笔未提供）` : known
  }
  if (col.key === 'asset_type') return assetTypeLabels[row.asset_type] || '其他'
  if (col.key === 'channel_name' && row.channel_name === null) {
    // 按资产分组时，同一资产跨多个渠道持仓无法归属单一渠道。
    return '多渠道'
  }
  const raw = row[col.key]
  if (raw === null) return missingValue
  const value = String(raw)
  switch (col.format) {
    case 'unitPrice': return unitPrice(value, row.currency)
    case 'money': return money(value)
    case 'signedMoney':
    case 'pct': return gainText(value, col.format)
    case 'weight': return `${value}%`
    case 'shares': return shareCount(value)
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
