<script setup lang="ts">
import { ref, onMounted, onUnmounted, watch } from 'vue'
import { useColumnSettings } from '@/composables/useColumnSettings'
import { useMobile } from '@/composables/useMobile'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ close: [] }>()

const mobile = useMobile()
const { allColumns, isVisible, toggle, reorder, reset, saveFailed } = useColumnSettings(mobile)

// ---------------------------------------------------------------------------
// 拖拽状态
// ---------------------------------------------------------------------------

const dragKey = ref<string | null>(null)   // 正在被拖的列 key
const dropTarget = ref<string | null>(null) // 鼠标悬停的插入位置 key（拖到该项前面）

function onDragStart(e: DragEvent, key: string): void {
  if (mobile.value) return
  dragKey.value = key
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', key)
  }
}

function onDragOver(e: DragEvent, key: string): void {
  if (mobile.value || !dragKey.value) return
  e.preventDefault()
  if (e.dataTransfer) e.dataTransfer.dropEffect = 'move'
  dropTarget.value = key
}

function onDragLeave(): void {
  dropTarget.value = null
}

function onDrop(e: DragEvent, key: string): void {
  if (mobile.value || !dragKey.value) return
  e.preventDefault()
  reorder(dragKey.value, key)
  onDragEnd()
}

function onDragEnd(): void {
  dragKey.value = null
  dropTarget.value = null
}

watch([mobile, () => props.open], onDragEnd)

// ---------------------------------------------------------------------------
// 面板关闭：点击外部 / Escape
// ---------------------------------------------------------------------------

function onBackdropClick(e: MouseEvent): void {
  if ((e.target as HTMLElement).dataset.backdrop === 'true') {
    emit('close')
  }
}

function onKeydown(e: KeyboardEvent): void {
  if (e.key === 'Escape') emit('close')
}

onMounted(() => document.addEventListener('keydown', onKeydown))
onUnmounted(() => document.removeEventListener('keydown', onKeydown))

</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="cs__backdrop"
      data-backdrop="true"
      @click="onBackdropClick"
    >
      <div class="cs__panel" role="dialog" aria-label="列设置">
        <div class="cs__header">
          <span class="cs__title">列设置</span>
          <button class="cs__close" type="button" aria-label="关闭" @click="emit('close')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </button>
        </div>

        <p v-if="mobile" class="cs__hint">卡片显示资产、场所、市值和收益率，其余开关仅影响桌面。</p>
        <ul class="cs__list">
          <li
            v-for="col in allColumns"
            :key="col.key"
            class="cs__item"
            :class="{
              'cs__item--dragging': dragKey === col.key,
              'cs__item--drop-before': dropTarget === col.key,
            }"
            :draggable="!mobile"
            @dragstart="onDragStart($event, col.key)"
            @dragover="onDragOver($event, col.key)"
            @dragleave="onDragLeave"
            @drop="onDrop($event, col.key)"
            @dragend="onDragEnd"
          >
            <!-- 拖拽手柄 -->
            <span v-if="!mobile" class="cs__handle" aria-hidden="true" title="拖拽排序">
              <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                <circle cx="9" cy="5" r="1.5" /><circle cx="15" cy="5" r="1.5" />
                <circle cx="9" cy="12" r="1.5" /><circle cx="15" cy="12" r="1.5" />
                <circle cx="9" cy="19" r="1.5" /><circle cx="15" cy="19" r="1.5" />
              </svg>
            </span>

            <span class="cs__label">{{ col.label }}</span>

            <!-- Toggle 开关 -->
            <button
              class="cs__toggle"
              :class="{ 'cs__toggle--on': isVisible(col.key) }"
              type="button"
              role="switch"
              :aria-checked="isVisible(col.key)"
              :aria-label="`${col.label} ${isVisible(col.key) ? '可见' : '隐藏'}`"
              @click="toggle(col.key)"
            >
              <span class="cs__toggle-knob" />
            </button>
          </li>
        </ul>

        <div class="cs__footer">
          <p v-if="saveFailed" class="cs__warning" role="status">无法保存列设置，刷新后可能丢失本次调整。</p>
          <button class="cs__reset" type="button" @click="reset">
            重置为默认
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
/* ------------------------------------------------------------------ */
/* 遮罩                                                               */
/* ------------------------------------------------------------------ */

.cs__backdrop {
  position: fixed;
  inset: 0;
  z-index: 300;
  display: flex;
  align-items: flex-start;
  justify-content: flex-end;
  padding: calc(56px + var(--safe-top)) calc(16px + var(--safe-right)) 0 0;
}

/* ------------------------------------------------------------------ */
/* 面板                                                               */
/* ------------------------------------------------------------------ */

.cs__panel {
  width: 280px;
  max-height: calc(100dvh - 80px - var(--safe-top) - var(--safe-bottom));
  display: flex;
  flex-direction: column;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  box-shadow: var(--shadow);
  overflow: hidden;
}

/* ------------------------------------------------------------------ */
/* 头部                                                               */
/* ------------------------------------------------------------------ */

.cs__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 14px;
  border-bottom: 1px solid var(--border);
}

.cs__title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-strong);
}

.cs__close {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
}

.cs__close:hover {
  background: var(--surface-muted);
  color: var(--text);
}

.cs__close svg {
  width: 14px;
  height: 14px;
}

/* ------------------------------------------------------------------ */
/* 列表                                                               */
/* ------------------------------------------------------------------ */

.cs__list {
  list-style: none;
  margin: 0;
  padding: 6px 0;
  overflow-y: auto;
  flex: 1;
}

.cs__item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 14px;
  cursor: grab;
  transition: background 0.12s ease, opacity 0.15s ease;
  position: relative;
}

.cs__item:hover {
  background: var(--surface-muted);
}

.cs__item--dragging {
  opacity: 0.35;
}

.cs__item--drop-before::before {
  content: '';
  position: absolute;
  top: 0;
  left: 14px;
  right: 14px;
  height: 2px;
  border-radius: 1px;
  background: var(--accent);
}

/* ------------------------------------------------------------------ */
/* 拖拽手柄                                                           */
/* ------------------------------------------------------------------ */

.cs__handle {
  flex-shrink: 0;
  width: 18px;
  height: 18px;
  color: var(--text-muted);
}

.cs__handle svg {
  width: 100%;
  height: 100%;
}

/* ------------------------------------------------------------------ */
/* 标签                                                               */
/* ------------------------------------------------------------------ */

.cs__label {
  flex: 1;
  font-size: 13.5px;
  color: var(--text);
  user-select: none;
}

/* ------------------------------------------------------------------ */
/* Toggle 开关                                                        */
/* ------------------------------------------------------------------ */

.cs__toggle {
  flex-shrink: 0;
  position: relative;
  width: 38px;
  height: 22px;
  padding: 0;
  border: none;
  border-radius: 11px;
  background: var(--border-strong);
  cursor: pointer;
  transition: background 0.18s ease;
}

.cs__toggle--on {
  background: var(--accent);
}

.cs__toggle-knob {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #fff;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.12);
  transition: transform 0.18s ease;
}

.cs__toggle--on .cs__toggle-knob {
  transform: translateX(16px);
}

/* ------------------------------------------------------------------ */
/* 底部                                                               */
/* ------------------------------------------------------------------ */

.cs__footer {
  padding: 10px 14px;
  border-top: 1px solid var(--border);
}

.cs__reset {
  width: 100%;
  padding: 7px 0;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--surface);
  font-size: 13px;
  color: var(--text-muted);
  cursor: pointer;
  transition: background 0.12s ease, color 0.12s ease;
}

.cs__reset:hover {
  background: var(--surface-muted);
  color: var(--text);
}

.cs__warning {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--warning);
}

/* ------------------------------------------------------------------ */
/* 响应式：移动端全宽                                                 */
/* ------------------------------------------------------------------ */

@media (max-width: 768px) {
  .cs__backdrop {
    padding: var(--safe-top) var(--safe-right) 0 var(--safe-left);
    align-items: flex-end;
    justify-content: center;
    background: rgb(0 0 0 / 20%);
  }

  .cs__panel {
    width: 100%;
    max-height: min(100dvh - var(--safe-top), max(75dvh, 360px));
    border-radius: 16px 16px 0 0;
  }

  .cs__header { padding-block: 4px; }
  .cs__close { width: 44px; height: 44px; }
  .cs__hint {
    margin: 0;
    padding: 8px 14px;
    font-size: 12px;
    color: var(--text-muted);
    background: var(--surface-muted);
  }
  .cs__list { overscroll-behavior: contain; }
  /* 触摸直接命中真实按钮，相邻开关留 4px 间隔，避免点到下一行。 */
  .cs__item { cursor: default; padding: 2px 8px 2px 14px; }
  .cs__toggle {
    width: 50px;
    height: 44px;
    background: transparent;
    border-radius: 0;
  }
  .cs__toggle::before {
    content: '';
    position: absolute;
    inset: 11px 6px;
    border-radius: 11px;
    background: var(--border-strong);
    transition: background 0.18s ease;
  }
  .cs__toggle--on::before { background: var(--accent); }
  .cs__toggle-knob { top: 13px; left: 8px; }
  .cs__footer { padding-bottom: calc(10px + var(--safe-bottom)); }
  .cs__reset { min-height: 44px; }
}
</style>
