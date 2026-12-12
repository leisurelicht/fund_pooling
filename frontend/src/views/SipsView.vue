<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { fetchSipPlans } from '@/api/portfolio'
import { session } from '@/auth/session'
import { pendingCreate, rememberCreate, type SIPCreateAttempt } from '@/components/sips/createRecovery'
import { ledgerRevision } from '@/composables/useRecordEntry'
import { useSIPPlans } from '@/composables/useSIPPlans'
import EmptyState from '@/components/shared/EmptyState.vue'
import SIPPlanCard from '@/components/sips/SIPPlanCard.vue'
import SIPPlanForm from '@/components/sips/SIPPlanForm.vue'
import type { SIPPlan } from '@/types/portfolio'

const { result, page, loading, error, load, stayOnPage, retry } = useSIPPlans()
const pageElement = ref<HTMLElement | null>(null)
const showEmptyGuide = ref(true)
const editing = ref<SIPPlan | null>(null)
const formOpen = ref(false)
const userId = session.user!.id
const pending = ref(pendingCreate(userId))
const recovered = ref<SIPPlan | null>(null)
const recovering = ref(false)
const lookupError = ref('')
const formInstance = ref(0)
let navigation = 0
let focusTarget: number | null = null

function advanceNavigation() {
  stayOnPage()
  focusTarget = null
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
onMounted(() => { if (pending.value) void checkCreate(navigation) })
onBeforeUnmount(advanceNavigation)
// Re-read the requested destination even if a save or page change is still loading.
watch(ledgerRevision, refreshDestination)
</script>

<template>
  <section ref="pageElement" class="page" :aria-busy="loading">
    <header class="page-header">
      <h2>定投计划</h2>
      <button v-if="result && (result.count || !showEmptyGuide)" type="button" class="ghost-button" @click="openForm()">新建计划</button>
    </header>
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
      <p v-if="result.all_ended" class="notice">没有进行中的计划</p>
      <div class="sip-grid">
        <SIPPlanCard v-for="plan in result.results" :key="plan.id" :plan="plan" @edit="openForm" />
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
.empty-actions { display: flex; flex-wrap: wrap; justify-content: center; gap: 8px; }
nav { display: flex; align-items: center; justify-content: center; gap: 12px; margin-top: 16px; }
.sip-error { margin-bottom: 12px; color: var(--error); }
@media (max-width: 640px) {
  /* 与主内容已有的 40px 底部留白合并，末张卡片和分页可滚到记一笔按钮上方。 */
  .page { padding-bottom: calc(88px + env(safe-area-inset-bottom, 0px)); }
}
</style>
