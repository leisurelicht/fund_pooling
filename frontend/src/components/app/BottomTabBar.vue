<script setup lang="ts">
import NavLinks from './NavLinks.vue'
</script>

<template>
  <nav class="bottom-tabs" aria-label="主导航">
    <NavLinks mobile />
  </nav>
</template>

<style scoped>
.bottom-tabs {
  position: fixed;
  inset: auto 0 0;
  z-index: 100;
  display: flex;
  height: var(--bottom-tabs-height);
  padding: 0 var(--safe-right) var(--safe-bottom) var(--safe-left);
  background: var(--surface);
  border-top: 1px solid var(--border);
}
</style>
