// Keep the dismissal in this tab through navigation and reloads. A fresh login
// starts a new session even when it opens the same ledger again.
const key = 'sip-calendar-notice-dismissed-owner'
let dismissedOwner: string | null = null
try { dismissedOwner = sessionStorage.getItem(key) }
catch { /* Storage can be disabled in this browser. */ }

export function isCalendarNoticeDismissed(owner: number): boolean {
  return dismissedOwner === String(owner)
}

export function setCalendarNoticeDismissed(owner: number | null) {
  dismissedOwner = owner === null ? null : String(owner)
  try {
    if (dismissedOwner === null) sessionStorage.removeItem(key)
    else sessionStorage.setItem(key, dismissedOwner)
  } catch { /* Keep the dismissal during in-app navigation if storage is unavailable. */ }
}
