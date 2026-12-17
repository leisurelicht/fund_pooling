import type { TransactionListRow } from '@/types/transactions'

// A reviewed pending debit and a posted trade have different consequences even
// though both actions use the same dialog. Keep the action stable across translations.
export const transactionActions = {
  edit: { label: '修改', dialog: 'edit' },
  editDebit: { label: '改实扣金额', dialog: 'edit' },
  delete: { label: '删除', dialog: 'edit' },
  confirm: { label: '确认', dialog: 'confirm' },
  completeRedemption: { label: '登记剩余结果', dialog: 'confirm' },
  reverse: { label: '撤销', dialog: 'reversal' },
  void: { label: '作废', dialog: 'reversal' },
  restore: { label: '恢复为待确认', dialog: 'reversal' },
  receipt: { label: '查看回单', dialog: 'receipt' },
  history: { label: '操作历史', dialog: 'receipt' },
} as const

export type TransactionAction = keyof typeof transactionActions

export function rowActions(row: TransactionListRow): TransactionAction[] {
  if (row.status === 'confirmed') {
    return row.venue === 'otc' && (row.type === 'buy' || row.type === 'sell')
      ? ['receipt', 'reverse'] : ['reverse']
  }
  if (row.status === 'voided') {
    if (row.source !== 'sip') return []
    return row.restorable_void_id ? ['restore', 'history'] : ['history']
  }
  if (row.status === 'failed') return ['receipt']
  if (Number(row.confirmed_shares) > 0) return ['receipt', 'completeRedemption']
  return row.source === 'sip' ? ['editDebit', 'void', 'confirm', 'history'] : ['edit', 'delete', 'confirm']
}

export function reviewedAction(row: TransactionListRow, action: TransactionAction): TransactionAction | null {
  // A reloaded confirmation can now be a partial fill, or have a final receipt.
  // Never reinterpret a stale edit, void or restore as a different mutation.
  const dialog = transactionActions[action].dialog
  if (dialog === 'receipt') return action
  if (dialog === 'confirm') {
    if (row.status !== 'pending') return 'receipt'
    return Number(row.confirmed_shares) > 0 ? 'completeRedemption' : 'confirm'
  }
  return rowActions(row).includes(action) ? action : null
}
