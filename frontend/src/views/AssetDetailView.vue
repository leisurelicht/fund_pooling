<script setup lang="ts">
import { useRoute } from 'vue-router'

const route = useRoute()
const code = route.params.code as string
</script>

<template>
  <div class="page">
    <h2 style="margin: 0 0 6px; font-size: 24px; font-weight: 650; color: var(--text-strong);">资产详情</h2>
    <p style="color: var(--text-muted);">代码：{{ code }} — 待实施</p>
  </div>
</template>