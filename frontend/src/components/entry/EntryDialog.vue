<script setup lang="ts">
import { onBeforeUnmount, onMounted, useTemplateRef, watch } from 'vue'

const props = defineProps<{ busy: boolean; transfer?: boolean; pending: boolean; error: string }>()
const emit = defineEmits<{ close: [] }>()
const dialog = useTemplateRef('dialog')
const body = useTemplateRef('body')

function close() {
  if (!props.busy) emit('close')
}

// 软键盘可能只缩小可视视口。让标题和提交栏随它移动，不改变缩放时的页面布局。
function fitViewport() {
  const viewport = window.visualViewport
  const root = dialog.value
  if (!root || !viewport) return
  const unzoomed = viewport.scale === 1
  root.style.setProperty('--entry-top', unzoomed ? `${viewport.offsetTop}px` : '')
  root.style.setProperty('--entry-height', unzoomed ? `${viewport.height}px` : '')
}

function resize() {
  fitViewport()
  const area = body.value
  if (!area || window.visualViewport?.scale !== 1 || window.innerWidth > 768) return
  const field = area.querySelector<HTMLElement>('input:focus, textarea:focus')
  if (!field) return
  // 只在视口改变时露出当前输入框，手动滚动时不抢位置。搜索框下方还要留出首条结果。
  const bounds = area.getBoundingClientRect()
  const input = field.getBoundingClientRect()
  const margin = field.matches('.as__input') ? 56 : 0
  const top = input.top - bounds.top
  const bottom = input.bottom + margin - bounds.bottom
  if (top < 0) area.scrollTop += top
  else if (bottom > 0) area.scrollTop += Math.min(top, bottom)
}

onMounted(() => {
  fitViewport()
  dialog.value?.showModal()
  window.visualViewport?.addEventListener('resize', resize)
  window.visualViewport?.addEventListener('scroll', fitViewport)
})
onBeforeUnmount(() => {
  window.visualViewport?.removeEventListener('resize', resize)
  window.visualViewport?.removeEventListener('scroll', fitViewport)
  dialog.value?.close()
})

// 在表单中途也可点提交，错误或待核对提示可能还在屏幕下方。
watch(() => [props.error, props.pending], () => {
  if (body.value && (props.error || props.pending)) body.value.scrollTop = body.value.scrollHeight
}, { flush: 'post' })
</script>

<template>
  <dialog ref="dialog" class="re__backdrop" :class="{ backdrop: transfer }"
    aria-labelledby="entry-title" :closedby="busy ? 'none' : 'closerequest'"
    @cancel.prevent="close" @click.self="close">
    <div class="re__panel">
      <div class="re__header">
        <button class="re__close" type="button" aria-label="关闭" :disabled="busy" @click="close">×</button>
        <h2 id="entry-title" class="re__title">
          <span v-if="transfer" id="transfer-title">持仓转移</span>
          <template v-else>记一笔</template>
        </h2>
      </div>
      <div ref="body" class="re__body"><slot /></div>
    </div>
  </dialog>
</template>

<style scoped>
.re__backdrop {
  position: fixed;
  inset: 0;
  width: 100%;
  height: 100%;
  max-width: none;
  max-height: none;
  overflow: hidden;
  padding: 24px;
  margin: 0;
  border: 0;
  color: var(--text);
  background: rgb(0 0 0 / 35%);
}
.re__backdrop[open] { display: grid; place-items: center; }
.re__backdrop::backdrop { background: transparent; }
.re__panel {
  width: 100%;
  max-width: 420px;
  max-height: calc(100dvh - 48px);
  min-width: 0;
  display: flex;
  flex-direction: column;
  background: var(--surface);
  border-radius: 14px;
  box-shadow: var(--shadow);
  overflow: hidden;
}
.re__header {
  display: flex;
  align-items: center;
  flex-direction: row-reverse;
  justify-content: space-between;
  padding: 16px 20px;
  border-bottom: 1px solid var(--border);
}
.re__title { margin: 0; font-size: 16px; font-weight: 600; color: var(--text-strong); }
.re__close {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
}
.re__close:hover { background: var(--surface-muted); color: var(--text); }
.re__body {
  flex: 1;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 20px 20px 16px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.re__body :deep(.as__input:has(+ .as__clear)) { padding-right: 42px; text-overflow: ellipsis; }
@media (width > 768px) {
  .backdrop { background: #0006; padding: 12px; }
  .backdrop .re__panel { max-width: 460px; max-height: 92dvh; border-radius: 12px; box-shadow: none; }
  .backdrop .re__header { display: block; padding-bottom: 14px; border: 0; }
  .backdrop .re__title { font-size: 20px; color: var(--text); }
  .backdrop .re__close { display: none; }
  .backdrop .re__body { padding: 0 20px 20px; }
}

@media (max-width: 768px) {
  :global(html:has(.re__backdrop[open])) { overflow: hidden; }
  .re__backdrop { padding: 0; background: var(--surface); }
  .re__panel {
    /* 提交栏和正文共用总高度，安全区不能挤占按钮或末项。 */
    --entry-footer-height: calc(52px + var(--safe-bottom));
    position: fixed;
    inset: 0;
    top: var(--entry-top, 0px);
    height: var(--entry-height, 100dvh);
    max-height: none;
    max-width: none;
    border-radius: 0;
    box-shadow: none;
    /* 使表单内部的 fixed 栏以面板为定位区域，正文单独滚动。 */
    contain: layout;
    padding: var(--safe-top) var(--safe-right) var(--entry-footer-height) var(--safe-left);
  }
  .re__header {
    flex: none;
    flex-direction: row;
    justify-content: start;
    gap: 6px;
    padding: 4px 6px;
  }
  .re__close { width: 44px; height: 44px; font-size: 24px; }
  .re__body :deep(.as__clear) { right: 4px; width: 32px; height: 32px; }
  .re__body { padding: 16px; overflow-wrap: anywhere; }
  .re__body :deep(:is(fieldset, label, select, input, textarea)) { min-width: 0; }
  .re__body :deep(:is(select, input:not([type=radio], [type=checkbox]), textarea)) {
    width: 100%;
    font-size: 16px;
  }
  /* iOS 原生日期输入会强制使用 content-box，100% 宽度再加内边距会越界。 */
  @supports (-webkit-touch-callout: none) {
    .re__body :deep(:is(input[type=date], input[type=datetime-local])) {
      appearance: none;
      min-height: 40px;
    }
  }
  .re__body :deep(.re__footer) {
    position: fixed;
    inset: auto 0 0;
    z-index: 301;
    height: var(--entry-footer-height);
    padding: 5px calc(16px + var(--safe-right)) calc(5px + var(--safe-bottom)) calc(16px + var(--safe-left));
    margin: 0;
    display: flex;
    align-items: stretch;
    background: var(--surface);
    border-top: 1px solid var(--border);
  }
  .re__body :deep(.re__footer button[type=button]:first-child) { display: none; }
  .re__body :deep(.re__footer button:last-child) {
    flex: 1;
    width: 100%;
    font-size: 16px;
    padding-block: 0;
  }
}
</style>
