import { onScopeDispose, ref, shallowRef, watch } from 'vue'
import type { User } from '@/api/auth'
import { ApiError } from '@/api/client'
import { fetchTransaction } from '@/api/transactions'
import { session } from '@/auth/session'
import { reviewedAction, transactionActions, type TransactionAction } from '@/components/transactions/actions'
import { ledgerReceipt, publishLedgerReceipt } from '@/stores/ledger'
import type { LedgerReceipt, TransactionReceipt } from '@/types/transactions'

interface SelectedTransaction {
  row: TransactionReceipt
  owner: User
  action: TransactionAction
  dialog: (typeof transactionActions)[TransactionAction]['dialog']
}

/** Read fresh facts before opening either list's dialog and publish only to the same account. */
export function useTransactionActions(refreshLists: () => Promise<unknown>) {
  const selected = shallowRef<SelectedTransaction | null>(null)
  const opening = ref(false)
  const actionError = ref('')
  let revision = 0

  function closeAction() {
    revision++
    selected.value = null
    opening.value = false
    actionError.value = ''
  }
  watch(() => session.user, closeAction, { flush: 'sync' })
  onScopeDispose(closeAction)

  async function missingTransaction() {
    closeAction()
    actionError.value = '该流水已删除或已无法访问。'
    await refreshLists()
  }

  async function openAction(id: number, requested: TransactionAction) {
    const owner = session.user
    if (!owner || opening.value) return
    closeAction()
    const current = revision
    ledgerReceipt.value = null
    opening.value = true
    try {
      const row = await fetchTransaction(id)
      if (revision !== current || owner !== session.user) return
      const action = reviewedAction(row, requested)
      if (!action) {
        actionError.value = '流水状态已更新，请重新核对'
        await refreshLists()
        return
      }
      selected.value = { row, owner, action, dialog: transactionActions[action].dialog }
    } catch (e) {
      if (revision !== current || owner !== session.user) return
      if (e instanceof ApiError && e.status === 404) await missingTransaction()
      else actionError.value = e instanceof Error ? e.message : '交易读取失败'
    } finally {
      if (revision === current) opening.value = false
    }
  }

  async function reloadSelected() {
    const target = selected.value
    if (target) await Promise.all([openAction(target.row.id, target.action), refreshLists()])
  }

  function confirmed(receipt: LedgerReceipt) {
    const target = selected.value
    if (!target || target.row.id !== receipt.id) return
    closeAction()
    publishLedgerReceipt(target.owner, receipt)
  }

  return { selected, opening, actionError, openAction, closeAction, missingTransaction, reloadSelected, confirmed }
}
