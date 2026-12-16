<script setup lang="ts">
import { computed, ref } from 'vue'

import { session } from '@/auth/session'
import NavLinks from './NavLinks.vue'

defineProps<{ mobile: boolean; loggingOut: boolean }>()
const emit = defineEmits<{ logout: [] }>()

const menuOpen = ref(false)
const username = computed(() => session.user?.username ?? '')
const avatarLetter = computed(() => username.value.charAt(0).toUpperCase())
</script>

<template>
  <header class="topbar">
    <div class="topbar__brand">
      <span class="brand__mark" aria-hidden="true"></span>
      <span class="topbar__title">资产账本</span>
    </div>

    <nav v-if="!mobile" class="topbar__nav" aria-label="主导航">
      <NavLinks />
    </nav>

    <div class="topbar__user">
      <button class="topbar__user-btn" type="button" :aria-label="username" :aria-expanded="menuOpen" @click="menuOpen = !menuOpen">
        <span class="topbar__avatar">{{ avatarLetter }}</span>
        <span class="topbar__username">{{ username }}</span>
      </button>
      <div v-if="menuOpen" class="topbar__menu">
        <button
          class="topbar__menu-item"
          type="button"
          :disabled="loggingOut"
          @click="emit('logout')"
        >
          {{ loggingOut ? '退出中…' : '退出登录' }}
        </button>
      </div>
    </div>
  </header>
</template>

<style scoped>
.topbar {
  position: sticky;
  top: 0;
  z-index: 100;
  display: flex;
  align-items: center;
  gap: 28px;
  height: calc(64px + var(--safe-top));
  padding: var(--safe-top) var(--layout-inset) 0;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
}

.topbar__brand {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.brand__mark {
  width: 34px;
  height: 34px;
}

.topbar__title {
  font-size: 16px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--text-strong);
  white-space: nowrap;
}

.topbar__nav {
  display: flex;
  align-items: center;
  gap: 4px;
  height: 100%;
}

.topbar__user {
  position: relative;
  margin-left: auto;
  min-width: 44px;
}

.topbar__user-btn {
  display: flex;
  max-width: 100%;
  align-items: center;
  gap: 8px;
  padding: 4px 8px 4px 4px;
  border: none;
  border-radius: 8px;
  background: transparent;
  cursor: pointer;
  transition: background 0.15s ease;
}

.topbar__user-btn::after {
  content: '';
  width: 6px;
  height: 6px;
  border: solid var(--text-muted);
  border-width: 0 1.5px 1.5px 0;
  transform: translateY(-2px) rotate(45deg);
}

.topbar__user-btn:hover {
  background: var(--surface-muted);
}

.topbar__avatar {
  display: grid;
  flex-shrink: 0;
  place-items: center;
  width: 32px;
  height: 32px;
  border-radius: 50%;
  font-size: 12.5px;
  font-weight: 700;
  color: var(--accent);
  background: var(--accent-soft);
}

.topbar__username {
  font-size: 14px;
  color: var(--text);
  max-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.topbar__menu {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  min-width: 120px;
  padding: 4px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  box-shadow: var(--shadow);
  z-index: 200;
}

.topbar__menu-item {
  width: 100%;
  padding: 8px 10px;
  border: none;
  border-radius: 6px;
  background: transparent;
  font-size: 13.5px;
  color: var(--error);
  text-align: left;
  cursor: pointer;
}

.topbar__menu-item:hover {
  background: var(--error-soft);
}

.topbar__menu-item:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

@media (max-width: 900px) {
  .topbar {
    gap: 12px;
  }
}

@media (max-width: 768px) {
  .topbar {
    height: calc(52px + var(--safe-top));
  }

  .topbar__username {
    display: none;
  }
}
</style>
