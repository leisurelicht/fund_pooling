import type { AssetDetailHolding } from '@/types/portfolio'

export interface HoldingsTotals {
  shares: string
  remainingCost: string
  marketValue: string | null
  holdingGain: string | null
  holdingGainPct: string | null
  cumulativeGainPct: string | null
  missingValuationCount: number
}

interface DecimalParts {
  negative: boolean
  whole: string
  fraction: string
}

function decimalParts(value: string): DecimalParts {
  const match = /^([+-]?)(\d+)(?:\.(\d*))?(?:[eE]([+-]?\d+))?$/.exec(value)
  if (!match) throw new TypeError(`Invalid decimal value: ${value}`)
  const digits = `${match[2]}${match[3] ?? ''}`
  const point = match[2]!.length + Number(match[4] ?? 0)
  const whole = point <= 0
    ? '0'
    : point >= digits.length
      ? digits + '0'.repeat(point - digits.length)
      : digits.slice(0, point)
  const fraction = point <= 0
    ? '0'.repeat(-point) + digits
    : point >= digits.length
      ? ''
      : digits.slice(point)
  return {
    negative: match[1] === '-',
    whole: whole.replace(/^0+(?=\d)/, ''),
    fraction,
  }
}

function scaledValue(value: string, scale: number): bigint {
  const parts = decimalParts(value)
  const magnitude = BigInt(parts.whole + parts.fraction.padEnd(scale, '0'))
  return parts.negative ? -magnitude : magnitude
}

function decimalString(value: bigint, scale: number): string {
  const negative = value < 0n
  const digits = (negative ? -value : value).toString().padStart(scale + 1, '0')
  if (scale === 0) return `${negative ? '-' : ''}${digits}`
  const whole = digits.slice(0, -scale)
  const fraction = digits.slice(-scale)
  return `${negative ? '-' : ''}${whole}.${fraction}`
}

function sumDecimals(values: string[]): string {
  if (!values.length) return '0'
  const parts = values.map(decimalParts)
  const scale = Math.max(...parts.map(({ fraction }) => fraction.length))
  return decimalString(values.reduce((sum, value) => sum + scaledValue(value, scale), 0n), scale)
}

/** Match Decimal.quantize's default ROUND_HALF_EVEN for monetary display totals. */
function roundHalfEven(value: string, places: number): string {
  const parts = decimalParts(value)
  if (parts.fraction.length <= places) {
    return decimalString(scaledValue(value, parts.fraction.length) * 10n ** BigInt(places - parts.fraction.length), places)
  }

  const scale = parts.fraction.length
  const divisor = 10n ** BigInt(scale - places)
  const scaled = scaledValue(value, scale)
  const negative = scaled < 0n
  const magnitude = negative ? -scaled : scaled
  let quotient = magnitude / divisor
  const remainder = magnitude % divisor
  if (remainder * 2n > divisor || (remainder * 2n === divisor && quotient % 2n === 1n)) quotient += 1n
  return decimalString(negative ? -quotient : quotient, places)
}

/** Combine unrounded CNY numerator and basis, then round to the displayed 0.01%. */
function percentFromAmounts(gain: string, basis: string): string | null {
  const parsedBasis = decimalParts(basis)
  const scale = Math.max(parsedBasis.fraction.length, decimalParts(gain).fraction.length)
  const numerator = scaledValue(gain, scale)
  const denominator = scaledValue(basis, scale)
  if (denominator <= 0n) return null

  const absolute = numerator < 0n ? -numerator : numerator
  const scaledNumerator = absolute * 10_000n
  let hundredths = scaledNumerator / denominator
  const remainder = scaledNumerator % denominator
  if (remainder * 2n > denominator || (remainder * 2n === denominator && hundredths % 2n === 1n)) {
    hundredths += 1n
  }
  const whole = hundredths / 100n
  const fraction = (hundredths % 100n).toString().padStart(2, '0')
  return `${numerator < 0n && hundredths !== 0n ? '-' : ''}${whole}.${fraction}`
}

export function holdingsTotals(rows: AssetDetailHolding[]): HoldingsTotals {
  const complete = rows.every(row => row.market_value_unrounded !== null && row.holding_gain_unrounded !== null)
  const rawRemainingCost = sumDecimals(rows.map(row => row.remaining_cost_unrounded))
  const rawHoldingGain = complete ? sumDecimals(rows.map(row => row.holding_gain_unrounded!)) : null
  const rawMarketValue = complete ? sumDecimals(rows.map(row => row.market_value_unrounded!)) : null
  const remainingCost = roundHalfEven(rawRemainingCost, 2)
  const holdingGain = rawHoldingGain === null ? null : roundHalfEven(rawHoldingGain, 2)
  const marketValue = rawMarketValue === null ? null : roundHalfEven(rawMarketValue, 2)
  const holdingGainPct = rawHoldingGain === null ? null : percentFromAmounts(rawHoldingGain, rawRemainingCost)

  const cumulativeGainPct = complete
    ? percentFromAmounts(
        sumDecimals(rows.map(row => row.gain_since_open)),
        sumDecimals(rows.map(row => row.invested_cost)),
      )
    : null

  return {
    shares: sumDecimals(rows.map(row => row.shares)),
    remainingCost,
    marketValue,
    holdingGain,
    holdingGainPct,
    cumulativeGainPct,
    missingValuationCount: rows.filter(row => row.market_value_unrounded === null).length,
  }
}
