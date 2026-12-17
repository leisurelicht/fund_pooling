import { onMounted, ref } from 'vue'
import { fetchSipPlans } from '@/api/sips'
import { pendingCreate, rememberCreate, type SIPCreateAttempt } from '@/stores/sips'
import type { SIPPlanPage } from '@/composables/useSIPPlanPage'
import type { SIPPlan } from '@/types/sips'

/** Recover an uncertain creation only by its original request key in this account. */
export function useSIPPlanEditor(userId: number, page: SIPPlanPage) {
  const { advanceNavigation, locate } = page
  const editing = ref<SIPPlan | null>(null)
  const formOpen = ref(false)
  const pending = ref(pendingCreate(userId))
  const recovered = ref<SIPPlan | null>(null)
  const recovering = ref(false)
  const lookupError = ref('')
  const formInstance = ref(0)

  function remember(attempt: SIPCreateAttempt | null) {
    pending.value = attempt
    recovered.value = null
    lookupError.value = ''
    rememberCreate(userId, attempt)
  }

  async function checkCreate(revision: number) {
    const key = pending.value?.key
    if (!key) return
    lookupError.value = ''
    try {
      const data = await fetchSipPlans({ create_request_id: key })
      if (revision !== page.revision() || pending.value?.key !== key) return
      const row = data.results[0]
      if (row) {
        recovered.value = row
        locate(row.id)
      } else {
        lookupError.value = '尚未查到上次新建的计划，可以用原请求重试。'
      }
    } catch {
      if (revision === page.revision() && pending.value?.key === key) lookupError.value = '暂时无法查询，可稍后核对或重试原请求。'
    }
  }
  function openForm(plan: SIPPlan | null = null) {
    const revision = advanceNavigation()
    editing.value = plan
    recovering.value = !plan && !!pending.value
    formInstance.value++
    formOpen.value = true
    if (recovering.value) void checkCreate(revision)
  }
  function uncertainCreate() {
    recovering.value = true
    void checkCreate(advanceNavigation())
  }
  function anotherCreate() {
    remember(null)
    openForm()
  }
  function closeForm(id?: number) {
    const revision = advanceNavigation()
    formOpen.value = false
    if (id) locate(id)
    else if (recovering.value) void checkCreate(revision)
  }
  function saved(id: number) {
    advanceNavigation()
    if (!editing.value) remember(null)
    formOpen.value = false
    locate(id)
  }

  onMounted(() => { if (pending.value) void checkCreate(page.revision()) })

  return {
    editing, formOpen, formInstance, pending, recovered, recovering, lookupError,
    openForm, closeForm, saved, remember, uncertainCreate, anotherCreate,
  }
}
