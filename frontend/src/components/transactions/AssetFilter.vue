<script setup lang="ts">
import { computed, nextTick, ref, useTemplateRef, watch } from 'vue'
import { searchAssets } from '@/api/marketData'
import type { Asset } from '@/types/marketData'

const props = defineProps<{ code?: string; name?: string }>()
const emit = defineEmits<{ change: [code: string] }>()
const trigger = useTemplateRef('trigger')
const input = useTemplateRef('input')
const panel = useTemplateRef('panel')
const open = ref(false)
const term = ref('')
const items = ref<Asset[]>([])
const picked = ref<Asset>()
const loading = ref(false)
const failed = ref(false)
const nextPage = ref<number | null>(null)
let revision = 0

// 仅转换显示文本，筛选时保留原始代码（包括历史代码中的换行）。
function displayCode(code: string) {
  return code.replace(/\r\n?|\n/g, '↵')
}

const label = computed(() => {
  if (!props.code) return '全部资产'
  const name = picked.value?.code === props.code ? picked.value.name : props.name
  return [displayCode(props.code), name].filter(Boolean).join(' · ')
})

async function load(page: number) {
  if (panel.value?.contains(document.activeElement)) input.value?.focus({ preventScroll: true })
  const current = ++revision
  loading.value = true
  failed.value = false
  try {
    const data = await searchAssets(term.value.trim(), page)
    if (current !== revision) return
    items.value = page === 1 ? data.results : [...items.value, ...data.results]
    nextPage.value = data.next ? page + 1 : null
  } catch {
    if (current === revision) failed.value = true
  } finally {
    if (current === revision) loading.value = false
  }
}

watch([open, term], ([visible, query], _, onCleanup) => {
  if (!visible) return
  items.value = []
  failed.value = false
  nextPage.value = null
  loading.value = true
  const timer = setTimeout(() => load(1), query ? 200 : 0)
  onCleanup(() => { revision++; clearTimeout(timer) })
})

async function toggle() {
  term.value = ''
  open.value = !open.value
  await nextTick()
  if (open.value) {
    input.value?.focus({ preventScroll: true })
    panel.value?.scrollIntoView({ block: 'nearest' })
  }
}

function close() {
  open.value = false
  trigger.value?.focus()
}

function choose(asset?: Asset) {
  picked.value = asset
  close()
  emit('change', asset?.code ?? '')
}

function blur(event: FocusEvent) {
  if (!(event.currentTarget as HTMLElement).contains(event.relatedTarget as Node | null)) open.value = false
}

function move(step: number) {
  const controls = panel.value?.querySelectorAll<HTMLElement>('input, button:not(:disabled)')
  if (!controls) return
  const index = Array.from(controls).findIndex(control => control === document.activeElement)
  controls[index + step]?.focus()
}
</script>

<template>
  <div class="asset-filter" @focusout="blur" @keydown.esc.stop="close">
    <button ref="trigger" type="button" id="transaction-asset" class="asset-trigger select-trigger"
            :aria-expanded="open" :title="label" @click="toggle">{{ label }}</button>
    <div v-if="open" ref="panel" class="asset-panel" @mousedown.prevent
         @keydown.down.prevent="move(1)" @keydown.up.prevent="move(-1)">
      <input ref="input" v-model="term" type="search" autocomplete="off" aria-label="搜索资产名称或代码"
             placeholder="搜索资产名称或代码" @mousedown.stop
             @keydown.enter.prevent="!$event.isComposing && items[0] && choose(items[0])" />
      <div class="options">
        <button v-if="!term" type="button" :aria-pressed="!code" @click="choose()">全部资产</button>
        <button v-for="asset in items" :key="asset.code" type="button"
                :aria-pressed="asset.code === code" @click="choose(asset)">
          {{ asset.name }} <small>{{ displayCode(asset.code) }}</small>
        </button>
        <p v-if="loading" role="status">加载中…</p>
        <button v-else-if="failed" type="button" @click="load(nextPage ?? 1)">加载失败，点击重试</button>
        <button v-else-if="nextPage" type="button" @click="load(nextPage)">加载更多</button>
        <p v-else-if="!items.length" role="status">未找到匹配的资产</p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.asset-filter { position: relative; min-width: 0; }
.asset-trigger {
  width: 100%;
  height: 38px;
  padding: 0 10px;
  overflow: hidden;
  white-space: nowrap;
  text-align: left;
  font-size: 14px;
  border: 1px solid var(--border);
  border-radius: 8px;
  color: var(--text-strong);
  background: var(--surface);
}
.asset-trigger:hover { border-color: var(--border-strong); }
.asset-trigger[aria-expanded="true"] { border-color: var(--accent); }
.asset-panel {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  z-index: 10;
  width: max(100%, min(320px, 100vw - 64px));
  padding: 10px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--surface);
  scroll-margin-bottom: var(--mobile-footer-space);
  box-shadow: 0 10px 32px #10235524;
}
.options { height: min(32vh, 230px); overflow: auto; margin-top: 6px; }
.options button, .options p {
  display: block;
  width: 100%;
  padding: 8px;
  margin: 0;
  background: transparent;
  color: var(--text);
  text-align: left;
  border: none;
  border-radius: 6px;
  font-size: 14px;
  overflow-wrap: anywhere;
}
.options button { cursor: pointer; }
.options button:hover, .options button:focus-visible { background: var(--surface-muted); outline-offset: -2px; }
.options button[aria-pressed="true"] { color: var(--accent); background: var(--accent-soft); }
.options small { display: block; color: var(--text-muted); }
</style>
