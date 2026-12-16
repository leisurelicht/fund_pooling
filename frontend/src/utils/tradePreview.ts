import type { Venue } from '@/types/transactions'
import { fixedDecimal, roundHalfUp, scaled } from './decimal.ts'

type Inputs = { venue: Venue; shares: string; nav: string; amount: string; fee: string }

function formatPositive(value: bigint, decimals: number): string | null {
  if (value <= 0n || value >= 10n ** 18n) return null
  return fixedDecimal(value, decimals)
}

/** One price × unit = 10⁻⁸ currency units, or 10⁻⁶ cents. Match exchange_fill exactly. */
export function tradePreview(kind: string, fields: Inputs): string {
  if (kind !== 'buy' && kind !== 'sell') return ''
  const price = scaled(fields.nav, 4, 12)
  const fee = scaled(fields.fee || '0', 2, 12)
  if (!price || fee == null) return ''
  const buyFee = kind === 'buy' ? fee : 0n
  if ((fields.venue === 'otc' && kind === 'buy') || (fields.venue === 'exchange' && !fields.shares)) {
    const amount = scaled(fields.amount, 2, 18)
    if (amount == null || amount <= buyFee || (kind === 'sell' && amount < fee)) return ''
    const shares = formatPositive(roundHalfUp((amount - buyFee) * 1_000_000n, price), 4)
    return shares ? '参考份额 ' + shares : ''
  }
  if (fields.venue === 'exchange' && !fields.amount) {
    const shares = scaled(fields.shares, 4, 18)
    if (!shares) return ''
    const gross = roundHalfUp(shares * price, 1_000_000n)
    if (gross === 0n || (kind === 'sell' && gross < fee)) return ''
    const amount = formatPositive(gross + buyFee, 2)
    return amount ? '换算金额 ' + amount : ''
  }
  return ''
}
