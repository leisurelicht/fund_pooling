<script setup lang="ts">
import { ref, onMounted, onUnmounted } from 'vue'
import { useColumnSettings } from '@/composables/useColumnSettings'

defineProps<{ open: boolean }>()
const emit = defineEmits<{ close: [] }>()

const { allColumns, settings, toggle, reorder, reset } = useColumnSettings()

// ---------------------------------------------------------------------------
// 拖拽状态
// ---------------------------------------------------------------------------

const dragKey = ref<string | null>(null)   // 正在被拖的列 key
const dropTarget = ref<string | null>(null) // 鼠标悬停的插入位置 key（拖到该项前面）

function onDragStart(e: DragEvent, key: string): void {
  dragKey.value = key
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', key)
  }
}

function onDragOver(e: DragEvent, key: string): void {
  e.preventDefault()
  if (e.dataTransfer) e.dataTransfer.dropEffect = 'move'
  dropTarget.value = key
}

function onDragLeave(): void {
  dropTarget.value = null
}

function onDrop(e: DragEvent, key: string): void {
  e.preventDefault()
  dropTarget.value = null
  const fromKey = dragKey.value ?? (e.dataTransfer?.getData('text/plain') ?? null)
  dragKey.value = null
  if (!fromKey || fromKey === key) return
  reorder(fromKey, key)
}

function onDragEnd(): void {
  dragKey.value = null
  dropTarget.value = null
}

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

function isVisible(key: string): boolean {
  return settings.value.find((s) => s.key === key)?.visible ?? false
}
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

        <ul class="cs__list">
          <li
            v-for="col in allColumns"
            :key="col.key"
            class="cs__item"
            :class="{
              'cs__item--dragging': dragKey === col.key,
              'cs__item--drop-before': dropTarget === col.key,
            }"
            draggable="true"
            @dragstart="onDragStart($event, col.key)"
            @dragover="onDragOver($event, col.key)"
            @dragleave="onDragLeave"
            @drop="onDrop($event, col.key)"
            @dragend="onDragEnd"
          >
            <!-- 拖拽手柄 -->
            <span class="cs__handle" aria-hidden="true" title="拖拽排序">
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
  padding: 56px 16px 0 0; /* 右对齐，避开顶栏 */
}

/* ------------------------------------------------------------------ */
/* 面板                                                               */
/* ------------------------------------------------------------------ */

.cs__panel {
  width: 280px;
  max-height: calc(100vh - 80px);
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

/* ------------------------------------------------------------------ */
/* 响应式：移动端全宽                                                 */
/* ------------------------------------------------------------------ */

@media (max-width: 640px) {
  .cs__backdrop {
    padding: 12px;
    align-items: flex-end;
    justify-content: center;
  }

  .cs__panel {
    width: 100%;
    max-height: 60vh;
    border-radius: 16px 16px 0 0;
  }
}
</style>