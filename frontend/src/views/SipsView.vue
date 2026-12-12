<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ApiError } from '@/api/client'
import { fetchSipPlans, updateSipPlan } from '@/api/portfolio'
import { session } from '@/auth/session'
import { isCalendarNoticeDismissed, setCalendarNoticeDismissed } from '@/components/sips/calendarNotice'
import { pendingCreate, rememberCreate, type SIPCreateAttempt } from '@/components/sips/createRecovery'
import { ledgerRevision } from '@/composables/useRecordEntry'
import { useSIPPlans } from '@/composables/useSIPPlans'
import EmptyState from '@/components/shared/EmptyState.vue'
import SIPPlanCard from '@/components/sips/SIPPlanCard.vue'
import SIPPlanForm from '@/components/sips/SIPPlanForm.vue'
import { statusLabel } from '@/components/sips/planDisplay'
import type { SIPPlan } from '@/types/portfolio'

const { result, page, loading, error, load, stayOnPage, retry } = useSIPPlans()
const pageElement = ref<HTMLElement | null>(null)
const showEmptyGuide = ref(true)
const dueNoticeDismissed = ref(false)
const editing = ref<SIPPlan | null>(null)
const formOpen = ref(false)
const userId = session.user!.id
const calendarNoticeDismissed = ref(isCalendarNoticeDismissed(userId))
const pending = ref(pendingCreate(userId))
const recovered = ref<SIPPlan | null>(null)
const recovering = ref(false)
const lookupError = ref('')
const formInstance = ref(0)
const changing = ref(new Set<number>())
const statusMessage = ref('')
interface StatusIssue {
  id: number
  name: string
  message: string
  verification: string
  checking: boolean
}
const statusIssues = reactive(new Map<number, StatusIssue>())
let mounted = true
let navigation = 0
let focusTarget: number | null = null

function dismissCalendarNotice() {
  calendarNoticeDismissed.value = true
  setCalendarNoticeDismissed(userId)
}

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

watch(result, async () => {
  const revision = navigation
  const id = focusTarget
  if (!id || formOpen.value) return
  await nextTick()
  if (revision === navigation && id === focusTarget && !formOpen.value) {
    pageElement.value?.querySelector<HTMLElement>(`#sip-plan-${id}`)?.focus()
    focusTarget = null
  }
})

function remember(attempt: SIPCreateAttempt | null) {
  pending.value = attempt
  recovered.value = null
  lookupError.value = ''
  rememberCreate(userId, attempt)
}
function locate(id: number) {
  focusTarget = id
  void load(1, id)
}
async function checkCreate(revision: number) {
  const key = pending.value?.key
  if (!key) return
  lookupError.value = ''
  try {
    const data = await fetchSipPlans({ create_request_id: key })
    if (revision !== navigation || pending.value?.key !== key) return
    const row = data.results[0]
    if (row) {
      recovered.value = row
      locate(row.id)
    } else {
      lookupError.value = '尚未查到上次新建的计划，可以用原请求重试。'
    }
  } catch {
    if (revision === navigation && pending.value?.key === key) lookupError.value = '暂时无法查询，可稍后核对或重试原请求。'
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
    if (revision === navigation && result.value) {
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
    if (mounted && revision === navigation) locate(plan.id)
    else if (mounted) void retry()
  }
}
onMounted(() => { if (pending.value) void checkCreate(navigation) })
onBeforeUnmount(() => { mounted = false; advanceNavigation() })
// Re-read the requested destination even if a save or page change is still loading.
watch(ledgerRevision, refreshDestination)
watch(() => result.value?.due_plan_count, () => { dueNoticeDismissed.value = false })
</script>

<template>
  <section ref="pageElement" class="page" :aria-busy="loading">
    <header class="page-header">
      <h2>定投计划</h2>
      <button v-if="result && (result.count || !showEmptyGuide)" type="button" class="ghost-button" @click="openForm()">新建计划</button>
    </header>
    <div v-if="result?.calendar_expired && !calendarNoticeDismissed" class="calendar-notice">
      <span role="status">交易日历需升级，当前按工作日判断</span>
      <button type="button" class="ghost-button" aria-label="关闭交易日历提示" @click="dismissCalendarNotice">关闭</button>
    </div>
    <p v-if="statusMessage" class="notice" role="status">{{ statusMessage }}</p>
    <div v-for="[id, issue] in statusIssues" :key="id" class="notice" role="status">
      {{ issue.message }} {{ issue.verification }}
      <button type="button" class="ghost-button" :aria-disabled="issue.checking"
        @click="checkStatus(issue, true)">核对计划状态</button>
      <button type="button" class="ghost-button" @click="statusIssues.delete(id)">关闭提示</button>
    </div>
    <p v-if="pending && !formOpen" class="notice" role="status">
      {{ recovered ? `已查到上次新建的计划 #${recovered.id}（${recovered.asset_name}）。` : '上次新建的结果待核对。' }}
      <button type="button" class="ghost-button" @click="openForm()">核对上次新建</button>
    </p>
    <div v-if="error" class="sip-error" role="alert">
      {{ error }} <button class="ghost-button" type="button" @click="refreshDestination">重试</button>
    </div>
    <p v-else-if="loading && !result" role="status">加载中…</p>
    <EmptyState v-if="result?.count === 0" title="暂无定投计划">
      <div v-if="showEmptyGuide" class="empty-actions">
        <button type="button" class="ghost-button" @click="openForm()">新建计划</button>
        <button type="button" class="ghost-button" @click="advanceNavigation(); showEmptyGuide = false">关闭引导</button>
      </div>
    </EmptyState>
    <template v-else-if="result">
      <button v-if="result.due_plan_count > 0 && !dueNoticeDismissed" type="button" class="due-notice"
        title="点击收起提示" @click="dueNoticeDismissed = true">
        <span aria-hidden="true">⚠</span> {{ result.due_plan_count }} 个计划有到期未确认的交易
        <span class="dismiss">收起</span>
      </button>
      <p v-if="result.all_ended" class="notice">没有进行中的计划</p>
      <div class="sip-grid">
        <SIPPlanCard v-for="plan in result.results" :key="plan.id" :plan="plan" :busy="changing.has(plan.id)"
          @edit="openForm" @change-status="changeStatus" />
      </div>
    </template>
    <nav v-if="result && (result.next || result.previous)" aria-label="定投计划分页">
      <button type="button" class="ghost-button" :disabled="loading || !result.previous" @click="goToPage(page - 1)">上一页</button>
      <span>第 {{ page }} 页</span>
      <button type="button" class="ghost-button" :disabled="loading || !result.next" @click="goToPage(page + 1)">下一页</button>
    </nav>
    <SIPPlanForm v-if="formOpen" :key="formInstance" :plan="editing"
      :recovery="recovering ? pending : null" :recovered="recovered" :lookup-error="lookupError"
      @remember="remember" @uncertain="uncertainCreate" @another="anotherCreate" @close="closeForm" @saved="saved" />
  </section>
</template>

<style scoped>
.page-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 16px; }
h2 { margin: 0; color: var(--text-strong); font-size: 24px; }
.sip-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 300px), 1fr)); gap: 12px; }
.notice { margin: 0 0 12px; }
.notice, nav span { color: var(--text-muted); font-size: 13px; }
.calendar-notice {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 8px 12px; margin-bottom: 12px; border-radius: 8px;
  background: var(--accent-soft); color: var(--text-strong);
}
.calendar-notice button { flex-shrink: 0; }
.due-notice {
  display: flex; align-items: center; gap: 6px; width: 100%; padding: 10px 12px; margin-bottom: 12px;
  border: 1px solid var(--warning); border-radius: 8px; background: var(--warning-soft);
  color: var(--warning); font: inherit; text-align: left; cursor: pointer;
}
.dismiss { margin-left: auto; font-size: 12px; }
.empty-actions { display: flex; flex-wrap: wrap; justify-content: center; gap: 8px; }
nav { display: flex; align-items: center; justify-content: center; gap: 12px; margin-top: 16px; }
.sip-error { margin-bottom: 12px; color: var(--error); }
@media (max-width: 640px) {
  /* 与主内容已有的 40px 底部留白合并，末张卡片和分页可滚到记一笔按钮上方。 */
  .page { padding-bottom: calc(88px + env(safe-area-inset-bottom, 0px)); }
}
</style>
