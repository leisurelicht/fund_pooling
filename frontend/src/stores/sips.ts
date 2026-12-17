import type { Currency } from '@/types/marketData'
import type { SIPPlanInput } from '@/types/sips'

export interface SIPCreateAttempt {
  key: string
  payload: SIPPlanInput
  assetName: string
  channelName: string
  currency: Currency
}

// null records an explicit clear. Storage may still return an older receipt
// after a failed write or removal, so only consult it before the first update.
const pending = new Map<number, SIPCreateAttempt | null>()
const storageKey = (owner: number) => `sip-pending-create:${owner}`

export function pendingCreate(owner: number): SIPCreateAttempt | null {
  const current = pending.get(owner)
  if (current !== undefined) return current
  try {
    const stored = sessionStorage.getItem(storageKey(owner))
    return stored ? JSON.parse(stored) as SIPCreateAttempt : null
  } catch { return null }
}

export function rememberCreate(owner: number, attempt: SIPCreateAttempt | null) {
  pending.set(owner, attempt)
  try {
    if (attempt) sessionStorage.setItem(storageKey(owner), JSON.stringify(attempt))
    else sessionStorage.removeItem(storageKey(owner))
  } catch { /* In-app navigation still has the receipt. */ }
}

const channelKey = (owner: number) => `sip-last-channel:${owner}`

export function lastChannel(owner: number): number | null {
  try { return Number(localStorage.getItem(channelKey(owner))) || null } catch { return null }
}

export function rememberChannel(owner: number, channel: number) {
  try { localStorage.setItem(channelKey(owner), String(channel)) } catch { /* Storage is optional. */ }
}

export function clearSipState(owner: number) {
  rememberCreate(owner, null)
  try { localStorage.removeItem(channelKey(owner)) } catch { /* Storage is optional. */ }
}
