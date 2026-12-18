import { onMounted, onScopeDispose, ref, shallowRef, watch } from 'vue'
import { ApiError } from '@/api/client'
import { cancelSipCreate, createSipPlan, fetchSipCreateRequest, registerSipCreate } from '@/api/sips'
import { session } from '@/auth/session'
import { clearReceipt } from '@/stores/ledger'
import { rememberChannel } from '@/stores/sips'
import type { SIPCreateRequest, SIPPlanInput } from '@/types/sips'
import { createRequestId } from '@/utils/requestId'

/**
 * 每个表单独立处理一次提交，只有首次登记成功才自动确认。
 * 流程结束、当前账本清空或表单卸载时，active 变为 false，迟到的回执随即失效。
 * 每次收到回执还要核对打开表单时的用户对象，避免会话更换后继续确认旧请求。
 */
export function useSIPCreation(
  userId: number,
  initial: SIPCreateRequest | null,
  onFinish: (planId: number | undefined, message: string) => void,
) {
  const intent = shallowRef(initial)
  const busy = ref(false)
  const error = ref('')
  const needsCheck = ref(!!initial)
  // Used only if the registration reply itself is lost. Never replay terms from browser storage.
  const registration = shallowRef<{ key: string; terms: SIPPlanInput } | null>(null)
  const owner = session.user
  let active = true
  const current = () => active && owner?.id === userId && session.user === owner
  watch(clearReceipt, receipt => {
    if (receipt?.user_id === userId) active = false
  }, { flush: 'sync' })

  function finish(id: number | undefined, message: string) {
    active = false
    onFinish(id, message)
  }

  function completed(id: number, channel: number) {
    rememberChannel(userId, channel)
    finish(id, `定投计划 #${id} 已创建。`)
  }

  function accept(row: SIPCreateRequest) {
    intent.value = row
    needsCheck.value = false
    if (row.status === 'completed' && row.plan_id) completed(row.plan_id, row.terms.channel_id)
    if (row.status === 'cancelled') finish(undefined, '已放弃本次新建，不会生成定投计划。')
    if (row.status === 'expired') finish(undefined, '新建请求已过期，请重新填写计划。')
  }

  async function verify(id: string) {
    needsCheck.value = true
    try {
      const latest = await fetchSipCreateRequest(id)
      if (current()) accept(latest)
    } catch (e) {
      if (!current()) return
      if (e instanceof ApiError && e.status === 404) {
        finish(undefined, '当前账本中已找不到这份请求，请核对计划列表。')
      } else {
        error.value = '暂时无法确认请求状态，请重新核对后再操作。'
      }
    }
  }

  async function act(row: SIPCreateRequest, action: 'confirm' | 'cancel') {
    try {
      if (action === 'cancel') {
        const result = await cancelSipCreate(row.id)
        if (current()) accept(result)
      } else {
        const plan = await createSipPlan(row.id)
        if (current()) completed(plan.id, plan.channel_id)
      }
    } catch (e) {
      if (!current()) return
      // The other tab may have won the race, or the write committed before the reply was lost.
      intent.value = row
      error.value = e instanceof ApiError && e.status < 500
        ? e.message : '未收到操作回执，已重新核对请求状态。'
      await verify(row.id)
    }
  }

  async function register(firstSubmit: boolean) {
    const draft = registration.value
    if (!draft) return
    let row: SIPCreateRequest
    try {
      row = await registerSipCreate(draft.terms, draft.key)
    } catch (e) {
      if (!current()) return
      if (e instanceof ApiError && e.status < 500) {
        registration.value = null
        error.value = e.message
      } else {
        error.value = '未收到登记回执。请用原请求重新核对登记，核对不会创建计划。'
      }
      return
    }
    if (!current()) return
    registration.value = null
    // Keep the original form visible during normal saving. Review only interrupted submissions.
    if (firstSubmit && row.status === 'pending') await act(row, 'confirm')
    else accept(row)
  }

  async function run(action: () => Promise<void>) {
    if (busy.value || !current()) return
    busy.value = true
    error.value = ''
    try { await action() } finally { busy.value = false }
  }

  async function submit(terms: SIPPlanInput) {
    if (intent.value || registration.value) return
    await run(async () => {
      registration.value = { terms, key: createRequestId() }
      await register(true)
    })
  }

  function check() {
    return run(async () => {
      if (intent.value) await verify(intent.value.id)
      else if (registration.value) await register(false)
    })
  }

  async function resolve(action: 'confirm' | 'cancel') {
    const row = intent.value
    if (needsCheck.value || row?.status !== 'pending') return
    await run(() => act(row, action))
  }

  function verifyOnFocus() {
    if (intent.value?.status === 'pending') void check()
  }
  onMounted(() => {
    if (initial) void check()
    if (typeof window !== 'undefined') window.addEventListener('focus', verifyOnFocus)
  })
  onScopeDispose(() => {
    active = false
    if (typeof window !== 'undefined') window.removeEventListener('focus', verifyOnFocus)
  })
  return { intent, busy, error, needsCheck, registration, submit, check, resolve }
}
