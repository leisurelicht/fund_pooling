import { ref, watch } from 'vue'
import type { User } from '@/api/auth'
import { session } from '@/auth/session'
import { rememberCreate } from '@/components/sips/createRecovery'
import type { LedgerCounts } from '@/types/dataManagement'
import type { LedgerReceipt } from '@/types/transactions'

export const ledgerRevision = ref(0)
export const ledgerReceipt = ref<LedgerReceipt | null>(null)
export const clearReceipt = ref<LedgerCounts | null>(null)
watch(() => session.user, () => {
  ledgerReceipt.value = null
  clearReceipt.value = null
  ledgerRevision.value = 0
}, { flush: 'sync' })

export function publishLedgerReceipt(owner: User | null, row: LedgerReceipt) {
  if (!owner || owner !== session.user) return
  clearReceipt.value = null
  ledgerReceipt.value = row
  ledgerRevision.value++
}

export function publishClearReceipt(owner: User, result: LedgerCounts) {
  if (owner !== session.user || owner.id !== result.user_id) return
  rememberCreate(owner.id, null)
  try { localStorage.removeItem(`sip-last-channel:${owner.id}`) } catch { /* 浏览器可能禁用存储 */ }
  ledgerReceipt.value = null
  clearReceipt.value = result
  ledgerRevision.value++
}
