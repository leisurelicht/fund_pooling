<script setup lang="ts">
defineProps<{
  title: string
  description?: string
}>()
</script>

<template>
  <div class="empty">
    <svg width="64" height="64" viewBox="0 0 64 64" fill="none" aria-hidden="true">
      <circle cx="32" cy="32" r="31" fill="var(--accent-soft)" />
      <g stroke="var(--accent)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round">
        <path d="M16 23h13l4 5h15v17H16z" fill="var(--surface)" />
        <path d="M16 45l4-13h31l-4 13z" fill="var(--accent-soft)" />
        <path d="M40 17v6m-3-3h6" />
      </g>
    </svg>
    <p class="empty__title">{{ title }}</p>
    <p v-if="description" class="empty__desc">{{ description }}</p>
    <slot />
  </div>
</template>

<style scoped>
.empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 64px 24px;
  text-align: center;
  border: 1px solid var(--border);
  border-radius: 16px;
  background: var(--surface);
  color: var(--text-muted);
}

.empty__title {
  margin: 0;
  margin-top: 8px;
  font-size: 16px;
  font-weight: 500;
  color: var(--text);
}

.empty__desc {
  margin: 0;
  font-size: 13px;
  color: var(--text-muted);
}
</style>