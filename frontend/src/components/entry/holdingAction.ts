import type { HoldingAction, HoldingOption } from '../../types/portfolio'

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
