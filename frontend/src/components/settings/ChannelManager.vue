<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue'
import { ApiError } from '@/api/client'
import { createChannel, deleteChannel, fetchChannels, updateChannel } from '@/api/portfolio'
import { ledgerRevision } from '@/stores/ledger'
import type { Channel, Paginated } from '@/types/portfolio'

const types: Record<Channel['type'], string> = {
  third_party: '第三方平台', bank: '银行', broker: '券商', direct: '直销',
}
const result = ref<Paginated<Channel> | null>(null)
const page = ref(1)
const loading = ref(false)
const loadError = ref('')
const notice = ref('')
const actionError = ref('')
const savedId = ref<number | null>(null)
const editing = ref<Channel | null>(null)
const modal = useTemplateRef('modal')
const deleting = ref<Channel | null>(null)
const deleteModal = useTemplateRef('deleteModal')
const name = ref('')
const type = ref<Channel['type']>('third_party')
const busy = ref(false)
const formError = ref('')
const tooLong = computed(() => Array.from(name.value.trim()).length > 64)
let active = true

async function load(target: number) {
  if (!active || loading.value) return
  loading.value = true
  loadError.value = ''
  page.value = target
  try {
    // 新建、改名、默认变更都可能跨页，同名渠道通过 ID 区分。
    while (active) {
      const revision = ledgerRevision.value
      const data = await fetchChannels({
        page: String(page.value), page_size: '10', include_archived: '1',
      })
      if (revision !== ledgerRevision.value) continue
      if (savedId.value && data.next && !data.results.some(row => row.id === savedId.value)) {
        page.value++
        continue
      }
      result.value = data
      return
    }
  } catch (error) {
    if (error instanceof ApiError && error.status === 404 && page.value > 1) {
      page.value = 1
      savedId.value = null
      loadError.value = '渠道列表已变化，请重新加载首页。'
    } else {
      loadError.value = '渠道加载失败，请重试。'
    }
  } finally {
    loading.value = false
  }
}

function changePage(target: number) {
  savedId.value = null
  notice.value = actionError.value = ''
  void load(target)
}

async function open(channel: Channel | null = null) {
  editing.value = channel
  name.value = channel?.name ?? ''
  formError.value = ''
  type.value = 'third_party'
  await nextTick()
  modal.value?.showModal()
}

async function refresh(channel: Channel, message: string) {
  actionError.value = ''
  notice.value = message
  savedId.value = channel.id
  await load(1)
}

async function save() {
  if (busy.value || loading.value || !name.value.trim() || tooLong.value) return
  busy.value = true
  formError.value = ''
  try {
    const channel = editing.value
      ? await updateChannel(editing.value.id, { name: name.value.trim() })
      : await createChannel({ name: name.value.trim(), type: type.value })
    if (!active) return
    modal.value?.close()
    await refresh(channel, `${editing.value ? '已改名为' : '已新建'}「${channel.name}」`)
  } catch (error) {
    if (error instanceof ApiError && error.status < 500) {
      formError.value = error.message
      if (error.status === 404) changePage(1)
    } else {
      // 同名渠道允许重复新建，连接中断时不能自动重发。
      formError.value = editing.value ? '未收到改名结果，请先关闭窗口核对渠道列表。'
        : '未收到新建结果，请先关闭窗口核对渠道列表，避免重复新建。'
      changePage(1)
    }
  } finally {
    busy.value = false
  }
}

async function changeStatus(channel: Channel, action: 'default' | 'archive') {
  if (busy.value || loading.value) return
  const makeDefault = action === 'default'
  if (makeDefault && (channel.is_archived || channel.is_default)) return
  busy.value = true
  actionError.value = notice.value = ''
  try {
    const changed = await updateChannel(channel.id, makeDefault
      ? { is_default: true } : { is_archived: !channel.is_archived })
    const state = makeDefault ? '已设为默认' : changed.is_archived ? '已归档' : '已取消归档'
    await refresh(changed, `「${changed.name}」${state}`)
  } catch (error) {
    actionError.value = error instanceof ApiError && error.status < 500
      ? error.message : '未收到操作结果，请先核对渠道列表。'
    savedId.value = null
    await load(page.value)
  } finally {
    busy.value = false
  }
}

async function askDelete(channel: Channel) {
  if (channel.is_used !== false || busy.value || loading.value) return
  deleting.value = channel
  await nextTick()
  deleteModal.value?.showModal()
}

async function confirmDelete() {
  const channel = deleting.value
  if (!channel || channel.is_used !== false || busy.value || loading.value) return
  busy.value = true
  actionError.value = notice.value = ''
  savedId.value = null
  let target = page.value
  try {
    await deleteChannel(channel.id)
    notice.value = `已删除「${channel.name}」`
    if (channel.is_default) target = 1
    else if (result.value?.results.length === 1 && target > 1) target--
  } catch (error) {
    // 打开确认窗口后仍可能出现新的引用，保留 409 原因并重读可用操作。
    actionError.value = error instanceof ApiError && error.status < 500
      ? error.message : '未收到删除结果，请先核对渠道列表。'
    if (error instanceof ApiError && error.status === 404) target = 1
  } finally {
    deleteModal.value?.close()
    deleting.value = null
    busy.value = false
  }
  await load(target)
}

// 用户可以留在设置页通过「记一笔」首次引用某个渠道。
watch(ledgerRevision, () => {
  if (!busy.value && !loading.value) changePage(page.value)
})

defineExpose({ loading })
onMounted(() => load(1))
onBeforeUnmount(() => { active = false })
</script>

<template>
  <section class="panel channels" aria-labelledby="channel-title">
    <header>
      <div>
        <h3 id="channel-title">渠道管理</h3>
        <span v-if="result && !loadError && !loading">{{ result.count }} 个渠道</span>
      </div>
      <button type="button" class="primary-button" :disabled="loading || busy" @click="open()">+ 新建渠道</button>
    </header>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="actionError" role="alert">{{ actionError }}</p>
    <p v-if="loading" role="status">正在加载渠道…</p>
    <p v-else-if="loadError" role="alert">
      {{ loadError }} <button type="button" class="ghost-button" @click="load(page)">重试</button>
    </p>
    <template v-else-if="result">
      <p v-if="!result.count">暂无渠道</p>
      <template v-else>
        <table aria-label="渠道列表">
          <thead>
            <tr><th>名称</th><th>类型</th><th>默认</th><th>状态</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="channel in result.results" :key="channel.id"
                :class="{ archived: channel.is_archived, saved: channel.id === savedId }">
              <td class="name">{{ channel.name }}</td>
              <td>{{ types[channel.type] }}</td>
              <td><span v-if="channel.is_default" class="badge">默认</span></td>
              <td>{{ channel.is_archived ? '已归档' : '使用中' }}</td>
              <td class="operations">
                <div>
                  <button type="button" :disabled="busy" @click="open(channel)">改名</button>
                  <button v-if="!channel.is_default && !channel.is_archived" type="button" :disabled="busy"
                          @click="changeStatus(channel, 'default')">设为默认</button>
                  <button type="button" :disabled="busy" @click="changeStatus(channel, 'archive')">
                    {{ channel.is_archived ? '取消归档' : '归档' }}
                  </button>
                  <button v-if="channel.is_used === false" type="button" class="danger"
                          :disabled="busy" @click="askDelete(channel)">删除</button>
                  <span v-else class="used">已使用</span>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
        <nav v-if="result.next || result.previous" aria-label="渠道分页">
          <button type="button" class="ghost-button" :disabled="busy || !result.previous" @click="changePage(page - 1)">上一页</button>
          <span>第 {{ page }} 页</span>
          <button type="button" class="ghost-button" :disabled="busy || !result.next" @click="changePage(page + 1)">下一页</button>
        </nav>
      </template>
    </template>
    <dialog ref="modal" aria-labelledby="channel-create" @cancel="busy && $event.preventDefault()">
      <form @submit.prevent="save">
        <h3 id="channel-create">{{ editing ? '修改渠道名称' : '新建渠道' }}</h3>
        <label class="field">渠道名称
          <input v-model="name" class="field__input" required autofocus :disabled="busy" placeholder="例如支付宝" />
        </label>
        <label v-if="!editing" class="field">渠道类型
          <select v-model="type" class="field__input" :disabled="busy">
            <option v-for="(label, value) in types" :key="value" :value="value">{{ label }}</option>
          </select>
        </label>
        <p v-if="tooLong || formError" class="alert" role="alert">
          {{ tooLong ? '渠道名称不能超过 64 个字符。' : formError }}
        </p>
        <footer>
          <button type="button" class="ghost-button" :disabled="busy" @click="modal?.close()">取消</button>
          <button type="submit" class="primary-button" :disabled="busy || loading || !name.trim() || tooLong">
            {{ busy ? '提交中…' : '保存' }}
          </button>
        </footer>
      </form>
    </dialog>
    <dialog ref="deleteModal" aria-labelledby="channel-delete" aria-describedby="channel-confirmation"
            @cancel="busy && $event.preventDefault()" @close="deleting = null">
      <h3 id="channel-delete">删除渠道</h3>
      <template v-if="deleting">
        <p id="channel-confirmation">确定删除渠道『{{ deleting.name }}』？已归档的渠道可直接归档而非删除。</p>
        <p>#{{ deleting.id }} · {{ types[deleting.type] }} · {{ deleting.is_archived ? '已归档' : '使用中' }}{{ deleting.is_default ? ' · 默认' : '' }}</p>
        <footer>
          <button type="button" autofocus class="ghost-button" :disabled="busy" @click="deleteModal?.close()">取消</button>
          <button type="button" class="primary-button danger" :disabled="busy" @click="confirmDelete">
            {{ busy ? '删除中…' : '确认删除' }}
          </button>
        </footer>
      </template>
    </dialog>
  </section>
</template>

<style scoped>
.channels { min-width: 0; font-size: 14px; overflow-wrap: anywhere; }
header, footer, nav { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
header { justify-content: space-between; margin-bottom: 14px; }
header h3 { margin-bottom: 0; }
header span, nav span, p, .archived { color: var(--text-muted); }
header span, nav span { font-size: 13px; }
p { margin: 10px 0 0; }
p[role="alert"] { color: var(--error); }
.notice { color: var(--ok); margin-bottom: 10px; }
table { width: 100%; border-spacing: 0; font-size: 13px; color: var(--text-strong); }
th, td { padding: 10px 6px; text-align: left; white-space: nowrap; border-bottom: 1px solid var(--border); }
th { color: var(--text-muted); background: var(--surface-muted); font-weight: 500; }
.name { width: 100%; white-space: normal; }
.operations { padding-block: 4px; }
.operations div { display: flex; gap: 8px; align-items: center; }
.operations button {
  padding: 7px 2px; font: inherit; color: var(--accent); cursor: pointer;
  border: 0; border-radius: 6px; background: none;
}
.operations button:hover { background: var(--accent-soft); }
.operations button:disabled { opacity: 0.6; cursor: not-allowed; }
.operations .danger { color: var(--error); }
.operations .danger:hover { background: var(--error-soft); }
.used { color: var(--text-muted); }
.primary-button.danger { background: var(--error); }
.saved { background: var(--accent-soft); }
.badge { padding: 2px 6px; border-radius: 6px; background: var(--accent-soft); color: var(--accent); font-size: 12px; }
nav { justify-content: center; margin-top: 14px; }
dialog {
  width: min(400px, calc(100% - 32px)); max-height: calc(100dvh - 32px);
  padding: 20px; border: 1px solid var(--border); border-radius: 16px;
  background: var(--surface); color: var(--text-strong);
}
dialog::backdrop { background: rgb(15 23 42 / 45%); }
.field { margin-top: 12px; }
.field__input { min-width: 0; }
footer { justify-content: flex-end; margin-top: 20px; }
@media (max-width: 520px) {
  table, thead, tbody { display: block; }
  tr { display: grid; grid-template-columns: minmax(0, 1fr) 6em 3.5em 4em; }
  th:last-child { display: none; }
  th, td { padding: 8px 3px; }
  td:not(.operations) { border: 0; }
  .operations { grid-column: 1 / -1; padding-top: 0; }
  .operations div { justify-content: flex-end; gap: 14px; }
  .operations button { padding: 9px 4px; }
  .ghost-button, .primary-button { padding: 9px 10px; }
}
</style>
