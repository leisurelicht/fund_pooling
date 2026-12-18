import { onMounted, onScopeDispose, ref, watch } from 'vue'
import { fetchSipCreateRequests } from '@/api/sips'
import { session } from '@/auth/session'
import { clearReceipt } from '@/stores/ledger'
import type { SIPPlanPage } from '@/composables/useSIPPlanPage'
import type { SIPCreateRequest, SIPPlan } from '@/types/sips'

/** Only the server can restore a pending creation. Reading the inbox never changes pages. */
export function useSIPPlanEditor(userId: number, page: SIPPlanPage) {
  const editing = ref<SIPPlan | null>(null)
  const formOpen = ref(false)
  const formInstance = ref(0)
  const pending = ref<SIPCreateRequest[]>([])
  const recovery = ref<SIPCreateRequest | null>(null)
  const lookupError = ref('')
  const checking = ref(true)
  let revision = 0

  async function loadRequests() {
    const current = ++revision
    checking.value = true
    lookupError.value = ''
    try {
      const items = await fetchSipCreateRequests()
      if (current !== revision || session.user?.id !== userId) return
      pending.value = items.filter(item => item.status === 'pending')
    } catch {
      if (current !== revision) return
      pending.value = []
      lookupError.value = '暂时无法核对待确认的定投请求，请重试。'
    } finally {
      if (current === revision) checking.value = false
    }
  }

  function openForm(plan: SIPPlan | null = null, request: SIPCreateRequest | null = null) {
    if (!plan && (checking.value || lookupError.value)) return
    page.advanceNavigation()
    editing.value = plan
    recovery.value = request
    formInstance.value++
    formOpen.value = true
  }

  function closeForm(id?: number, message = '') {
    page.advanceNavigation()
    formOpen.value = false
    recovery.value = null
    if (message) page.statusMessage.value = message
    if (id) {
      if (!editing.value) void loadRequests()
      page.locate(id)
    } else if (!editing.value) {
      refreshBook()
    }
  }

  function refreshBook() {
    if (formOpen.value) return
    // A different tab may have confirmed or cleared the requests while this tab was away.
    void loadRequests()
    void page.retry()
  }
  onMounted(() => {
    void loadRequests()
    if (typeof window !== 'undefined') window.addEventListener('focus', refreshBook)
  })
  onScopeDispose(() => {
    revision++
    if (typeof window !== 'undefined') window.removeEventListener('focus', refreshBook)
  })
  watch(clearReceipt, receipt => {
    if (receipt?.user_id !== userId) return
    revision++
    pending.value = []
    recovery.value = null
    formOpen.value = false
    checking.value = false
    lookupError.value = ''
  }, { flush: 'sync' })

  return {
    editing, formOpen, formInstance, pending, recovery, lookupError, checking,
    loadRequests, openForm, closeForm,
  }
}
