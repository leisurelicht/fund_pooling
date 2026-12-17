import { onScopeDispose, reactive, ref } from 'vue'
import { ApiError } from '@/api/client'
import { fetchSipPlans, updateSipPlan } from '@/api/sips'
import { statusLabel } from '@/components/sips/planDisplay'
import type { SIPPlanPage } from '@/composables/useSIPPlanPage'
import type { SIPPlan } from '@/types/sips'

interface StatusIssue {
  id: number
  name: string
  message: string
  verification: string
  checking: boolean
}

/** Serialize changes per card and distinguish rejected changes from lost receipts. */
export function useSIPPlanStatus(page: SIPPlanPage) {
  const { result, advanceNavigation, statusMessage, retry, locate } = page
  const changing = ref(new Set<number>())
  const statusIssues = reactive(new Map<number, StatusIssue>())
  let mounted = true
  onScopeDispose(() => { mounted = false })

  async function checkStatus(issue: StatusIssue, refreshPage = false) {
    if (issue.checking) return
    issue.checking = true
    issue.verification = '正在核对当前状态。'
    try {
      const data = await fetchSipPlans({ locate: issue.id })
      const row = data.results.find(item => item.id === issue.id)
      issue.verification = row
        ? `已核对，${issue.name}当前为「${statusLabel[row.status]}」。`
        : `当前账本中找不到计划 #${issue.id}。`
      if (refreshPage && mounted && statusIssues.get(issue.id) === issue) void retry()
    } catch {
      issue.verification = '暂时无法核对，请稍后重试。'
    } finally {
      issue.checking = false
    }
  }
  async function changeStatus(plan: SIPPlan, status: SIPPlan['status']) {
    if (changing.value.has(plan.id)) return
    if (status === 'ended' && !window.confirm(
      `结束「${plan.asset_name} · ${plan.channel_name}」的定投计划 #${plan.id}？结束后无法恢复。已有扣款会保留，待确认交易仍可处理。`,
    )) return
    const revision = advanceNavigation()
    statusIssues.delete(plan.id)
    changing.value.add(plan.id)
    const name = `${plan.asset_name}（计划 #${plan.id}）`
    try {
      const updated = await updateSipPlan(plan.id, { status }, plan.version)
      if (!mounted) return
      if (revision === page.revision() && result.value) {
        const rows = result.value.results
        const index = rows.findIndex(row => row.id === updated.id)
        if (index >= 0) rows[index] = updated
        if (rows.length === result.value.count) result.value.all_ended = rows.every(row => row.status === 'ended')
        statusMessage.value = `${name}${status === 'active' ? '已恢复' : statusLabel[updated.status]}。`
      }
    } catch (e) {
      if (mounted) {
        const action = { active: '恢复', paused: '暂停', ended: '结束' }[status]
        const rejected = e instanceof ApiError && e.status < 500
        const issue = reactive<StatusIssue>({
          id: plan.id, name, verification: '', checking: false,
          message: rejected ? `${name}的${action}请求未执行。${e.message}` : `${name}的${action}请求未收到成功回执。`,
        })
        statusIssues.set(plan.id, issue)
        if (!rejected) void checkStatus(issue)
      }
    } finally {
      changing.value.delete(plan.id)
      // A status change can move a card across pages. Preserve any newer page, dialog or focus.
      if (mounted && revision === page.revision()) locate(plan.id)
      else if (mounted) void retry()
    }
  }

  return { changing, statusIssues, checkStatus, changeStatus }
}
