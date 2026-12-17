<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import { session } from '@/auth/session'
import { isCalendarNoticeDismissed, setCalendarNoticeDismissed } from '@/stores/calendarNotice'
import { useSIPPlanPage } from '@/composables/useSIPPlanPage'
import { useSIPPlanEditor } from '@/composables/useSIPPlanEditor'
import { useSIPPlanStatus } from '@/composables/useSIPPlanStatus'
import { usePageScroll } from '@/composables/usePageScroll'
import EmptyState from '@/components/shared/EmptyState.vue'
import SIPPlanCard from '@/components/sips/SIPPlanCard.vue'
import SIPPlanForm from '@/components/sips/SIPPlanForm.vue'

const userId = session.user!.id
const plans = useSIPPlanPage()
const { result, page, loading, error, goToPage, refreshDestination, statusMessage } = plans
const { changing, statusIssues, checkStatus, changeStatus } = useSIPPlanStatus(plans)
const {
  editing, formOpen, formInstance, pending, recovered, recovering, lookupError,
  openForm, closeForm, saved, remember, uncertainCreate, anotherCreate,
} = useSIPPlanEditor(userId, plans)

usePageScroll(() => loading.value)
const pageElement = ref<HTMLElement | null>(null)
const dueNoticeDismissed = ref(false)
const calendarNoticeDismissed = ref(isCalendarNoticeDismissed(userId))

function dismissCalendarNotice() {
  calendarNoticeDismissed.value = true
  setCalendarNoticeDismissed(userId)
}

watch(result, async () => {
  const revision = plans.revision()
  const id = plans.focusTarget()
  if (!id || formOpen.value) return
  await nextTick()
  if (revision === plans.revision() && !formOpen.value) plans.focusSavedCard(pageElement.value, id)
})
watch(() => result.value?.due_plan_count, () => { dueNoticeDismissed.value = false })
</script>

<template>
  <section ref="pageElement" class="page" :aria-busy="loading">
    <header class="page-header">
      <h2>定投计划</h2>
      <button v-if="result?.count" type="button" class="ghost-button" @click="openForm()">新建计划</button>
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
      <button type="button" class="ghost-button" @click="openForm()">新建计划</button>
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
    <SIPPlanForm v-if="formOpen" :key="formInstance" :user-id="userId" :plan="editing"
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
nav { display: flex; align-items: center; justify-content: center; gap: 12px; margin-top: 16px; }
.sip-error { margin-bottom: 12px; color: var(--error); }
</style>
