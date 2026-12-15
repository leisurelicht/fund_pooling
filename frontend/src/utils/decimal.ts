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

export function fixedDecimal(value: bigint, decimals: number): string {
  const digits = value.toString().padStart(decimals + 1, '0')
  return digits.slice(0, -decimals) + '.' + digits.slice(-decimals)
}
