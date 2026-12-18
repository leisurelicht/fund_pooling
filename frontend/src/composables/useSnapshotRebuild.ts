import { onScopeDispose, ref, shallowRef, watch } from 'vue'
import { fetchSnapshotRebuild } from '@/api/snapshots'
import { session } from '@/auth/session'
import { ledgerReceipt, ledgerRevision } from '@/stores/ledger'
import type { SnapshotRebuildStatus } from '@/types/snapshots'

/** A completed replay can update both live positions and settled returns. */
export const snapshotRevision = ref(0)
const manualRevision = ref(0)
const quoteRevision = ref(0)

function inProgress(state: SnapshotRebuildStatus | null) {
  return state?.status === 'pending' || state?.status === 'syncing' || state?.status === 'delayed'
}

export function snapshotsRecalculated() {
  manualRevision.value++
}

/** A lost response can still mean the shared quote and the replay request committed. */
export async function trackQuoteWrite<T>(request: Promise<T>): Promise<T> {
  const owner = session.user
  try {
    return await request
  } finally {
    if (owner && owner === session.user) quoteRevision.value++
  }
}

/** One monitor in the authenticated layout, independent of the lifetime of a receipt. */
export function useSnapshotRebuild() {
  const state = shallowRef<SnapshotRebuildStatus | null>(null)
  const unavailable = ref(false)
  let timer: ReturnType<typeof setTimeout> | undefined
  let request: AbortController | undefined
  let refreshOnFinish = false

  function stop() {
    clearTimeout(timer)
    request?.abort()
  }

  async function check() {
    stop()
    const owner = session.user
    if (!owner || document.hidden) return
    const controller = new AbortController()
    request = controller
    try {
      const result = await fetchSnapshotRebuild(controller.signal)
      if (controller.signal.aborted || owner !== session.user) return
      // A scheduled backfill can start and finish between two idle polls, with no local receipt.
      const historyChanged = state.value?.status === 'idle' && result.status === 'idle'
        && (state.value.settled_count !== result.settled_count
          || state.value.history_updated_at !== result.history_updated_at)
      const recovered = state.value?.status === 'failed' && result.status === 'idle'
      state.value = result
      unavailable.value = false
      if (inProgress(result)) {
        refreshOnFinish = true
      } else if (refreshOnFinish || historyChanged || recovered) {
        snapshotRevision.value++
        refreshOnFinish = false
      }
    } catch {
      if (controller.signal.aborted || owner !== session.user) return
      unavailable.value = true
    }
    timer = setTimeout(check, unavailable.value ? 10_000 : inProgress(state.value) ? 2_000 : 60_000)
  }

  watch(() => session.user, (owner, previous) => {
    state.value = null
    unavailable.value = false
    refreshOnFinish = false
    stop()
    // A new account remounts the layout. Reloading the same account keeps this monitor.
    if (owner && owner.id === previous?.id) void check()
  }, { flush: 'sync' })
  watch(ledgerRevision, () => {
    // A short replay can finish between the trade response and the first status read.
    if (ledgerReceipt.value?.recalculate_ranges?.length) refreshOnFinish = true
    void check()
  })
  watch(manualRevision, () => {
    // The response covers local replay. Wait for any quote pass before refreshing readers.
    refreshOnFinish = true
    state.value = null
    void check()
  })
  watch(quoteRevision, () => {
    // An idle-to-idle revision also catches a worker that finished before the response.
    // Avoid a second refresh for an unrelated quote or an unchanged price.
    if (!state.value) refreshOnFinish = true
    void check()
  }, { flush: 'sync' })
  onScopeDispose(stop)
  return { state, unavailable, check }
}
