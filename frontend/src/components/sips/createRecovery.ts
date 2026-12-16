import type { Currency } from '@/types/marketData'
import type { SIPPlanInput } from '@/types/portfolio'

export interface SIPCreateAttempt {
  key: string
  payload: SIPPlanInput
  assetName: string
  channelName: string
  currency: Currency
}

// Scope the unresolved request to this tab and ledger. Keep an in-memory fallback
// for browsers that disallow session storage but still navigate within the app.
const pending = new Map<number, SIPCreateAttempt>()
const storageKey = (owner: number) => `sip-pending-create:${owner}`

export function pendingCreate(owner: number): SIPCreateAttempt | null {
  try {
    const stored = sessionStorage.getItem(storageKey(owner))
    if (stored) return JSON.parse(stored) as SIPCreateAttempt
  } catch { /* Continue with the in-memory receipt. */ }
  return pending.get(owner) ?? null
}

export function rememberCreate(owner: number, attempt: SIPCreateAttempt | null) {
  if (attempt) pending.set(owner, attempt)
  else pending.delete(owner)
  try {
    if (attempt) sessionStorage.setItem(storageKey(owner), JSON.stringify(attempt))
    else sessionStorage.removeItem(storageKey(owner))
  } catch { /* In-app navigation still has the receipt. */ }
}
