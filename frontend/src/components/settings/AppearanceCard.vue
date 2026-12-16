<script setup lang="ts">
import { useAppearance } from '@/composables/useAppearance'
import { preferences } from '@/stores/preferences'

const { appearance, ready, error, update } = useAppearance()
const themes = { system: '跟随系统', light: '浅色', dark: '深色' }
</script>

<template>
  <section class="panel appearance" aria-labelledby="appearance-title">
    <h3 id="appearance-title">外观</h3>
    <div class="row" role="radiogroup" aria-labelledby="theme-label">
      <strong id="theme-label">主题</strong>
      <div class="themes">
        <label v-for="(label, theme) in themes" :key="theme">
          <input type="radio" name="theme" :value="theme" :disabled="!ready" :checked="appearance.theme === theme"
                 @change="update({ theme })" />
          <span>{{ label }}</span>
        </label>
      </div>
    </div>
    <div class="row">
      <strong>绿涨红跌</strong>
      <button type="button" role="switch" aria-label="绿涨红跌" :disabled="!ready" :aria-checked="appearance.green_up"
              @click="update({ green_up: !appearance.green_up })"></button>
    </div>
    <p v-if="preferences?.loadFailed" role="alert">
      外观偏好加载失败。<button type="button" class="ghost-button" @click="preferences.refresh()">重试</button>
    </p>
    <p v-else-if="error" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.appearance { min-width: 0; font-size: 14px; }
.row {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 8px 12px; padding: 12px 20px 12px 0;
}
.row + .row { border-top: 1px solid var(--border); }
strong { color: var(--text-strong); font-weight: 600; }
.themes { display: flex; padding: 3px; border-radius: 10px; background: var(--surface-muted); }
label { position: relative; cursor: pointer; }
input { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; opacity: 0; cursor: pointer; }
span { display: block; padding: 9px 12px; font-size: 13px; border-radius: 8px; }
input:checked + span { color: var(--text-strong); background: var(--surface); box-shadow: inset 0 0 0 1px var(--accent); }
input:focus-visible + span { outline: 2px solid var(--accent); outline-offset: 1px; }
p { color: var(--warning); margin: 0; font-size: 13px; }
@media (max-width: 768px) {
  .row { padding-inline-end: 40px; }
}
</style>
