<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue'
import { ApiError } from '@/api/client'
import { createUserChannel, deleteUserChannel, fetchUserChannels, updateUserChannel } from '@/api/channels'
import { ledgerRevision } from '@/stores/ledger'
import { channelTypes, type Channel, type UserChannel } from '@/types/channels'
import ChannelPresetPicker from './ChannelPresetPicker.vue'
import type { Paginated } from '@/types/pagination'

const result = ref<Paginated<UserChannel> | null>(null)
const page = ref(1)
const loading = ref(false)
const loadError = ref('')
const notice = ref('')
const actionError = ref('')
const savedId = ref<number | null>(null)
const editing = ref<UserChannel | null>(null)
const modal = useTemplateRef('modal')
const deleting = ref<UserChannel | null>(null)
const deleteModal = useTemplateRef('deleteModal')
const name = ref('')
const type = ref<UserChannel['type']>('third_party')
const source = ref<'preset' | 'private'>('private')
const selected = ref<Channel | null>(null)
const pickerKey = ref(0)
const dialogOpen = ref(false)
const isPreset = computed(() => source.value === 'preset')
const restore = computed(() => isPreset.value && selected.value?.is_archived === true)
const busy = ref(false)
const formError = ref('')
const tooLong = computed(() => Array.from(name.value.trim()).length > 64)
const canSave = computed(() => {
  if (busy.value || loading.value || tooLong.value) return false
  if (!isPreset.value) return !!name.value.trim() && !!type.value
  if (editing.value) return true
  return !!selected.value && (selected.value.user_channel_id === null || restore.value)
})
const submitText = computed(() => {
  if (busy.value) return '提交中…'
  if (restore.value) return '恢复渠道'
  if (editing.value) return '保存'
  return isPreset.value ? '添加渠道' : '创建私有渠道'
})
let active = true

function showAccessError(error: unknown) {
  if (!(error instanceof ApiError) || error.status !== 403) return false
  // 旧标签页重读仍会被拒绝，隐藏旧列表并提示用户刷新页面。
  result.value = null
  savedId.value = null
  loadError.value = error.message
  return true
}

async function load(target: number) {
  if (!active || loading.value) return
  loading.value = true
  loadError.value = ''
  page.value = target
  try {
    // 新建、改名、默认变更都可能跨页，同名渠道通过 ID 区分。
    while (active) {
      const revision = ledgerRevision.value
      const data = await fetchUserChannels({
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
    if (showAccessError(error)) return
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

function selectPreset(row: Channel | null) {
  if (selected.value?.id === row?.id) return
  selected.value = row
  name.value = formError.value = ''
}

function switchSource(next: 'preset' | 'private') {
  if (busy.value || editing.value || source.value === next) return
  source.value = next
  selected.value = null
  name.value = formError.value = ''
}

async function open(channel: UserChannel | null = null) {
  if (busy.value || loading.value) return
  editing.value = channel
  source.value = !channel || channel.preset_id ? 'preset' : 'private'
  selected.value = null
  name.value = channel ? (isPreset.value ? channel.alias : channel.name) : ''
  type.value = channel?.type ?? 'third_party'
  formError.value = ''
  dialogOpen.value = true
  await nextTick()
  modal.value?.showModal()
}

async function refresh(channel: UserChannel, message: string) {
  actionError.value = ''
  notice.value = message
  savedId.value = channel.id
  await load(1)
}

async function save() {
  if (!canSave.value) return
  busy.value = true
  formError.value = ''
  const value = name.value.trim()
  const row = editing.value
  const preset = selected.value
  try {
    let channel: UserChannel
    if (row && isPreset.value) {
      channel = await updateUserChannel(row.id, { alias: value })
    } else if (preset && preset.user_channel_id !== null && preset.is_archived) {
      channel = await updateUserChannel(preset.user_channel_id, { is_archived: false })
    } else if (preset) {
      channel = await createUserChannel({ preset_id: preset.id, alias: value || undefined })
    } else if (type.value && !isPreset.value) {
      channel = row
        ? await updateUserChannel(row.id, { name: value, type: row.type === type.value ? undefined : type.value })
        : await createUserChannel({ name: value, type: type.value })
    } else return
    if (!active) return
    modal.value?.close()
    const action = row ? '已更新' : restore.value ? '已恢复' : preset ? '已添加' : '已新建'
    await refresh(channel, `${action}「${channel.name}」`)
  } catch (error) {
    if (error instanceof ApiError && error.status < 500) {
      formError.value = error.message
      if (showAccessError(error)) return
      if (error.status === 404 || error.status === 409) {
        if (preset) {
          selected.value = null
          pickerKey.value++
        }
        changePage(1)
      }
    } else {
      // 网络中断后只重读，避免同名私有渠道被重复创建。
      formError.value = '未收到操作结果，请先关闭窗口核对渠道列表。'
      changePage(1)
    }
  } finally {
    busy.value = false
  }
}

async function changeStatus(channel: UserChannel, action: 'default' | 'archive') {
  if (busy.value || loading.value) return
  const makeDefault = action === 'default'
  if (makeDefault && (channel.is_archived || channel.is_default)) return
  busy.value = true
  actionError.value = notice.value = ''
  try {
    const changed = await updateUserChannel(channel.id, makeDefault
      ? { is_default: true } : { is_archived: !channel.is_archived })
    const state = makeDefault ? '已设为默认' : changed.is_archived ? '已归档' : '已取消归档'
    await refresh(changed, `「${changed.name}」${state}`)
  } catch (error) {
    if (showAccessError(error)) return
    actionError.value = error instanceof ApiError && error.status < 500
      ? error.message : '未收到操作结果，请先核对渠道列表。'
    savedId.value = null
    await load(page.value)
  } finally {
    busy.value = false
  }
}

async function askDelete(channel: UserChannel) {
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
    await deleteUserChannel(channel.id)
    notice.value = `已删除「${channel.name}」`
    if (channel.is_default) target = 1
    else if (result.value?.results.length === 1 && target > 1) target--
  } catch (error) {
    if (showAccessError(error)) return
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
      <button type="button" class="primary-button" :disabled="loading || busy" @click="open()">+ 添加渠道</button>
    </header>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="actionError" role="alert">{{ actionError }}</p>
    <p v-if="loading" role="status">正在加载渠道…</p>
    <p v-else-if="loadError" role="alert">
      {{ loadError }} <button type="button" class="ghost-button" @click="load(page)">重试</button>
    </p>
    <template v-else-if="result">
      <p v-if="!result.count">从系统预置中选择平台，或创建仅自己使用的私有渠道。</p>
      <template v-else>
        <table aria-label="渠道列表">
          <thead>
            <tr><th>名称</th><th>类型</th><th>默认</th><th>状态</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="channel in result.results" :key="channel.id"
                :class="{ archived: channel.is_archived, saved: channel.id === savedId }">
              <td class="name">
                <strong>{{ channel.name }}</strong>
                <small>{{ channel.preset_id ? (channel.alias ? '预置 · ' + channel.preset_name : '系统预置') : '私有渠道' }}</small>
              </td>
              <td>{{ channel.type ? channelTypes[channel.type] : '未分类' }}</td>
              <td><span v-if="channel.is_default" class="badge">默认</span></td>
              <td>{{ channel.is_archived ? '已归档' : '使用中' }}</td>
              <td class="operations">
                <div>
                  <button type="button" :disabled="busy" @click="open(channel)">{{ channel.preset_id ? '别名' : '编辑' }}</button>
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
    <dialog ref="modal" aria-labelledby="channel-create" @cancel="busy && $event.preventDefault()"
            @close="dialogOpen = false">
      <form @submit.prevent="save">
        <h3 id="channel-create">{{ editing ? (isPreset ? '设置个人别名' : '编辑私有渠道') : '添加渠道' }}</h3>
        <div v-if="!editing" class="sources" role="group" aria-label="渠道来源">
          <button type="button" :aria-pressed="isPreset" :disabled="busy" @click="switchSource('preset')">系统预置</button>
          <button type="button" :aria-pressed="!isPreset" :disabled="busy" @click="switchSource('private')">私有渠道</button>
        </div>
        <template v-if="isPreset">
          <ChannelPresetPicker v-if="!editing && dialogOpen" :key="pickerKey"
                               :selected="selected" :busy="busy" @select="selectPreset" />
          <p v-if="restore">恢复「{{ selected?.name }}」后将保留原别名及账本记录。</p>
          <template v-else-if="editing || selected">
            <label class="field">
              <span>个人别名 <small>选填，留空使用「{{ editing?.preset_name ?? selected?.name }}」</small></span>
              <input v-model="name" class="field__input" :disabled="busy"
                     :placeholder="editing?.preset_name ?? selected?.name" />
            </label>
          </template>
          <p v-else>选择一个平台添加到你的账本。</p>
        </template>
        <template v-else>
          <p>私有渠道仅保存在你的账本中。</p>
          <label class="field">渠道名称
            <input v-model="name" class="field__input" required :disabled="busy" placeholder="例如家庭理财账户" />
          </label>
          <label class="field">渠道类型
            <select v-model="type" class="field__input" required :disabled="busy">
              <option v-if="!type" value="" disabled>请选择渠道类型</option>
              <option v-for="(label, value) in channelTypes" :key="value" :value="value">{{ label }}</option>
            </select>
          </label>
        </template>
        <p v-if="tooLong || formError" class="alert" role="alert">
          {{ tooLong ? '名称或别名不能超过 64 个字符。' : formError }}
        </p>
        <footer>
          <button type="button" class="ghost-button" :disabled="busy" @click="modal?.close()">取消</button>
          <button type="submit" class="primary-button" :disabled="!canSave">{{ submitText }}</button>
        </footer>
      </form>
    </dialog>
    <dialog ref="deleteModal" aria-labelledby="channel-delete" aria-describedby="channel-confirmation"
            @cancel="busy && $event.preventDefault()" @close="deleting = null">
      <h3 id="channel-delete">删除渠道</h3>
      <template v-if="deleting">
        <p id="channel-confirmation">确定从我的账本删除「{{ deleting.name }}」？{{ deleting.preset_id ? '系统预置平台仍可重新添加。' : '删除后无法恢复此私有渠道。' }}</p>
        <p>#{{ deleting.id }} · {{ deleting.type ? channelTypes[deleting.type] : '未分类' }} · {{ deleting.is_archived ? '已归档' : '使用中' }}{{ deleting.is_default ? ' · 默认' : '' }}</p>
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
.channels { container-type: inline-size; min-width: 0; font-size: 14px; overflow-wrap: anywhere; }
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
.name strong { font-weight: 550; }
.name small { display: block; font-size: 12px; }
small { color: var(--text-muted); }
.sources { display: grid; grid-template-columns: 1fr 1fr; gap: 4px; padding: 4px; border-radius: 12px; background: var(--surface-muted); }
.sources button {
  font: inherit; border: 0; padding: 8px; border-radius: 9px; cursor: pointer;
  color: var(--text); background: transparent;
}
.sources button[aria-pressed="true"] { color: var(--accent); background: var(--surface); box-shadow: var(--shadow); font-weight: 600; }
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
  width: min(480px, calc(100% - 32px)); max-height: calc(100dvh - 32px);
  padding: 20px; border: 1px solid var(--border); border-radius: 16px;
  background: var(--surface); color: var(--text-strong);
}
dialog::backdrop { background: rgb(15 23 42 / 45%); }
.field { margin-top: 12px; }
.field__input { min-width: 0; }
footer { justify-content: flex-end; margin-top: 20px; }
@container (max-width: 480px) {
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
