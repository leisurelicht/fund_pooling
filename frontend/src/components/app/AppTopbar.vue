<script setup lang="ts">
import { computed, ref } from 'vue'

import { session } from '@/auth/session'

defineProps<{ loggingOut: boolean }>()
const emit = defineEmits<{ logout: [] }>()

const menuOpen = ref(false)
const username = computed(() => session.user?.username ?? '')
const avatarLetter = computed(() => username.value.charAt(0).toUpperCase())

const navItems = [
  { to: '/', label: '总览', icon: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z' },
  { to: '/transactions', label: '交易', icon: 'M7 4v16M4 7l3-3 3 3M17 20V4M14 17l3 3 3-3' },
  { to: '/sips', label: '定投', icon: 'M5 5h14a1 1 0 011 1v13a1 1 0 01-1 1H5a1 1 0 01-1-1V6a1 1 0 011-1zM4 9h16M8 3v4M16 3v4' },
  { to: '/analysis', label: '分析', icon: 'M4 20V4M4 20h16M8 16l4-5 3 2 4-6' },
  { to: '/settings', label: '设置', icon: 'M4 8h5M13 8h7M11 6a2 2 0 1 1 0 4a2 2 0 1 1 0-4M4 15h8M16 15h4M14 13a2 2 0 1 1 0 4a2 2 0 1 1 0-4' },
]
</script>

<template>
  <header class="topbar">
    <div class="topbar__brand">
      <span class="topbar__logo" aria-hidden="true">账</span>
      <span class="topbar__title">资产账本</span>
    </div>

    <nav class="topbar__nav" aria-label="主导航">
      <RouterLink
        v-for="item in navItems"
        :key="item.to"
        :to="item.to"
        class="topbar__link"
        active-class="topbar__link--active"
      >
        <svg
          class="topbar__icon"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="1.75"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path :d="item.icon" />
        </svg>
        <span>{{ item.label }}</span>
      </RouterLink>
    </nav>

    <div class="topbar__user">
      <button class="topbar__user-btn" type="button" :aria-label="username" @click="menuOpen = !menuOpen">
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
  height: 56px;
  padding: 0 32px;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
}

.topbar__brand {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.topbar__logo {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: 9px;
  font-size: 12.5px;
  font-weight: 700;
  color: #fff;
  background: var(--accent);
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
  align-items: stretch;
  gap: 4px;
  height: 100%;
}

.topbar__link {
  position: relative;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 14px;
  font-size: 15px;
  font-weight: 500;
  color: var(--text);
  text-decoration: none;
  white-space: nowrap;
  transition: color 0.15s ease;
}

.topbar__link:hover {
  color: var(--text-strong);
}

.topbar__link--active {
  color: var(--accent);
  font-weight: 600;
}

.topbar__link--active::after {
  content: '';
  position: absolute;
  left: 12px;
  right: 12px;
  bottom: 0;
  height: 2px;
  border-radius: 2px 2px 0 0;
  background: var(--accent);
}

.topbar__icon {
  width: 20px;
  height: 20px;
  flex-shrink: 0;
}

.topbar__user {
  position: relative;
  margin-left: auto;
  flex-shrink: 0;
}

.topbar__user-btn {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 8px 4px 4px;
  border: none;
  border-radius: 8px;
  background: transparent;
  cursor: pointer;
  transition: background 0.15s ease;
}

.topbar__user-btn:hover {
  background: var(--surface-muted);
}

.topbar__avatar {
  display: grid;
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

@media (max-width: 640px) {
  .topbar {
    height: 52px;
    padding: 0 16px;
    gap: 12px;
  }

  .topbar__title,
  .topbar__username {
    display: none;
  }

  .topbar__nav {
    position: fixed;
    left: 0;
    right: 0;
    bottom: 0;
    height: auto;
    gap: 0;
    padding: 6px 0 calc(6px + env(safe-area-inset-bottom, 0px));
    background: var(--surface);
    border-top: 1px solid var(--border);
    z-index: 100;
  }

  .topbar__link {
    flex: 1;
    flex-direction: column;
    gap: 3px;
    padding: 4px 0;
    font-size: 11px;
  }

  .topbar__link--active::after {
    display: none;
  }

  .topbar__icon {
    width: 22px;
    height: 22px;
  }
}
</style>