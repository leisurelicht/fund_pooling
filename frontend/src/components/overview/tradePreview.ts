import type { Venue } from '../../types/portfolio'

type Inputs = { venue: Venue; shares: string; nav: string; amount: string; fee: string }

/** Parse the nonnegative, fixed-scale numbers accepted by the DRF entry fields. */
export function scaled(text: string, decimals: number, digits: number): bigint | null {
  if (!/^\d+(?:\.\d+)?$/.test(text)) return null
  const [whole = '', fraction = ''] = text.split('.')
  const integer = whole.replace(/^0+/, '')
  if (integer.length > digits - decimals || fraction.length > decimals) return null
  return BigInt(integer + fraction.padEnd(decimals, '0'))
}

export function roundHalfUp(numerator: bigint, denominator: bigint): bigint {
  return (2n * numerator + denominator) / (2n * denominator)
}

function formatPositive(value: bigint, decimals: number): string | null {
  if (value <= 0n || value >= 10n ** 18n) return null
  return fixedDecimal(value, decimals)
}

export function fixedDecimal(value: bigint, decimals: number): string {
  const digits = value.toString().padStart(decimals + 1, '0')
  return digits.slice(0, -decimals) + '.' + digits.slice(-decimals)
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
