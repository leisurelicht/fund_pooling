<script setup lang="ts">
defineProps<{ mobile?: boolean }>()

const navItems = [
  { to: '/', label: '总览', icon: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z' },
  { to: '/transactions', label: '交易', icon: 'M7 4v16M4 7l3-3 3 3M17 20V4M14 17l3 3 3-3' },
  { to: '/sips', label: '定投', icon: 'M5 5h14a1 1 0 011 1v13a1 1 0 01-1 1H5a1 1 0 01-1-1V6a1 1 0 011-1zM4 9h16M8 3v4M16 3v4' },
  { to: '/analysis', label: '分析', icon: 'M4 20V4M4 20h16M8 16l4-5 3 2 4-6' },
  { to: '/settings', label: '设置', icon: 'M4 8h5M13 8h7M11 6a2 2 0 1 1 0 4a2 2 0 1 1 0-4M4 15h8M16 15h4M14 13a2 2 0 1 1 0 4a2 2 0 1 1 0-4' },
]
const mobileItems = navItems.filter(item => item.to !== '/analysis')
</script>

<template>
  <RouterLink
    v-for="item in mobile ? mobileItems : navItems"
    :key="item.to"
    :to="item.to"
    class="nav-link"
    active-class="nav-link--active"
  >
    <svg
      class="nav-icon"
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
</template>

<style scoped>
.nav-link {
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

.nav-link:hover {
  text-decoration: none;
}

@media (min-width: 769px) {
  .nav-link:not(.nav-link--active):hover {
    color: var(--text-strong);
  }
}

.nav-link--active {
  color: var(--accent);
  font-weight: 600;
}

.nav-link--active::after {
  content: '';
  position: absolute;
  left: 12px;
  right: 12px;
  bottom: 0;
  height: 2px;
  border-radius: 2px 2px 0 0;
  background: var(--accent);
}

.nav-icon {
  width: 20px;
  height: 20px;
  flex-shrink: 0;
}

@media (max-width: 900px) {
  .nav-link {
    padding-inline: 9px;
  }
}

@media (max-width: 768px) {
  .nav-link {
    flex: 1;
    flex-direction: column;
    justify-content: center;
    gap: 3px;
    padding: 0;
    font-size: 11px;
    line-height: 1.25;
    color: var(--text-muted);
  }

  .nav-link--active {
    color: var(--accent);
  }

  .nav-link--active::after {
    display: none;
  }

  .nav-icon {
    width: 22px;
    height: 22px;
  }
}
</style>
