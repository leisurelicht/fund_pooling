import type { HoldingAction, HoldingOption } from '../../types/portfolio'

/** LAN deployments using HTTP have getRandomValues but may lack randomUUID. */
export function createRequestId(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6]! & 0x0f) | 0x40
  bytes[8] = (bytes[8]! & 0x3f) | 0x80
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

export function suggestedRate(row: HoldingOption | null): string {
  if (!row) return ''
  return row.currency === 'CNY' ? '1' : (row.valuation_fx_rate ?? '')
}

export function actionPayload(kind: HoldingAction, row: HoldingOption, fields: {
  date: string; amount: string; shares: string; nav: string; rate: string; notes: string
}, requestId: string) {
  return {
    type: kind,
    asset_code: row.asset_code,
    channel_id: row.channel_id,
    venue: row.venue,
    trade_date: fields.date,
    fx_rate: row.currency === 'CNY' ? '1' : fields.rate,
    amount: kind === 'share_adjustment' ? '0' : fields.amount,
    shares: kind === 'cash_dividend' ? '0' : fields.shares,
    ...(kind === 'reinvest_dividend' ? { nav: fields.nav } : {}),
    notes: fields.notes,
    client_request_id: requestId,
  }
}
