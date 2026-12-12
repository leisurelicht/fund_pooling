<script setup lang="ts">
import { useRoute } from 'vue-router'
const route = useRoute()
</script>

<template>
  <div class="page">
    <h2 style="margin: 0 0 6px; font-size: 24px; font-weight: 650; color: var(--text-strong);">交易记录</h2>
    <section v-if="route.query.form === 'transfer'" aria-label="持仓转移">
      <h3>持仓转移</h3>
      <p>转移表单将在交易转移功能上线后开放。</p>
    </section>
    <p v-else style="color: var(--text-muted);">待实施</p>
  </div>
</template>