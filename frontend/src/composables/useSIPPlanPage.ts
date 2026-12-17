import { onScopeDispose, ref, watch } from 'vue'
import { useSIPPlans } from '@/composables/useSIPPlans'
import { ledgerRevision } from '@/stores/ledger'

/** Keep later user navigation ahead of delayed save, lookup or status responses. */
export function useSIPPlanPage() {
  const { result, page, loading, error, load, stayOnPage, retry } = useSIPPlans()
  const statusMessage = ref('')
  let navigation = 0
  let focusTarget: number | null = null

  function advanceNavigation() {
    stayOnPage()
    focusTarget = null
    statusMessage.value = ''
    return ++navigation
  }

  function goToPage(target: number) {
    advanceNavigation()
    void load(target)
  }

  function refreshDestination() {
    // Retry the same page/card and its pending focus. A preceding recovery lookup
    // can no longer start a different navigation when its response arrives.
    navigation++
    void retry()
  }

  function locate(id: number) {
    focusTarget = id
    void load(1, id)
  }

  function focusSavedCard(root: HTMLElement | null, id: number) {
    if (id !== focusTarget) return
    root?.querySelector<HTMLElement>(`#sip-plan-${id}`)?.focus()
    focusTarget = null
  }

  watch(ledgerRevision, refreshDestination)
  onScopeDispose(advanceNavigation)

  return {
    result, page, loading, error, retry, statusMessage,
    advanceNavigation, goToPage, refreshDestination, locate,
    revision: () => navigation, focusTarget: () => focusTarget, focusSavedCard,
  }
}

export type SIPPlanPage = ReturnType<typeof useSIPPlanPage>
