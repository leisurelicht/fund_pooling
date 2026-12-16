import type { RecentTransaction, TransactionListRow, TransactionType } from '@/types/transactions'

export const typeNames: Record<TransactionType, string> = {
  buy: '买入', sell: '卖出', cash_dividend: '现金分红', reinvest_dividend: '红利再投',
  share_adjustment: '份额调整', transfer_out: '转出', transfer_in: '转入', opening_balance: '初始持仓',
}

export function statusName(row: RecentTransaction) {
  if (row.status === 'failed') return row.type === 'sell' ? '赎回失败' : '申购失败，全额应退'
  if (row.status === 'voided') return '已作废'
  if (row.status === 'confirmed') return Number(row.cancelled_shares) > 0 ? '部分成交，已结束' : '已确认'
  return Number(row.confirmed_shares) > 0 ? '部分成交，余量延期' : '待确认'
}

export function missingShares(row: RecentTransaction) {
  if (row.status === 'pending') return '待定'
  if (row.status === 'failed' || (row.status === 'voided' && row.confirmed_amount == null)) return '未成交'
  return '—'
}

export function rowActions(row: TransactionListRow): string[] {
  if (row.status === 'confirmed') return row.venue === 'otc' && ['buy', 'sell'].includes(row.type)
    ? ['查看回单', '撤销'] : ['撤销']
  if (row.status === 'voided') return row.source === 'sip' ? [...(row.restorable_void_id ? ['恢复为待确认'] : []), '操作历史'] : []
  if (row.status === 'failed') return ['查看回单']
  if (Number(row.confirmed_shares) > 0) return ['查看回单', '登记剩余结果']
  return row.source === 'sip' ? ['改实扣金额', '作废', '确认', '操作历史'] : ['修改', '删除', '确认']
}
