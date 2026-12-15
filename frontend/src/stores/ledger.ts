import { ref, watch } from 'vue'
import type { User } from '@/api/auth'
import { session } from '@/auth/session'
import type { LedgerReceipt } from '@/types/portfolio'

export const ledgerRevision = ref(0)
export const ledgerReceipt = ref<LedgerReceipt | null>(null)
watch(() => session.user, () => {
  ledgerReceipt.value = null
  ledgerRevision.value = 0
}, { flush: 'sync' })

export function publishLedgerReceipt(owner: User | null, row: LedgerReceipt) {
  if (!owner || owner !== session.user) return
  ledgerReceipt.value = row
  ledgerRevision.value++
}
