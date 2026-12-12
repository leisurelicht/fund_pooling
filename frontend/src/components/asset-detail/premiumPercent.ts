import { fixedDecimal, roundHalfUp, scaled } from '../overview/tradePreview.ts'
import { missingValue } from '../shared/numberDisplay.ts'

export function premiumPercent(close: string | undefined, nav: string | undefined): string {
  // Both API prices have four decimal places. Work in ten-thousandths so a
  // half-basis-point premium or discount rounds exactly, even at the price limit.
  const closeUnits = scaled(close ?? '', 4, 12)
  const navUnits = scaled(nav ?? '', 4, 12)
  if (closeUnits === null || !navUnits) return missingValue
  const discount = closeUnits < navUnits
  const difference = discount ? navUnits - closeUnits : closeUnits - navUnits
  const basisPoints = roundHalfUp(difference * 10_000n, navUnits)
  if (basisPoints === 0n) return '0.00%'
  return `${discount ? '-' : '+'}${fixedDecimal(basisPoints, 2)}%`
}
