<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import RecordEntry from '@/components/overview/RecordEntry.vue'
import AppTopbar from '@/components/app/AppTopbar.vue'
import { logout } from '@/auth/session'

const route = useRoute()
const router = useRouter()
const showChrome = computed(() => !route.meta.public && route.meta.bare !== true)
const isBare = computed(() => route.meta.bare === true)
const loggingOut = ref(false)

async function handleLogout() {
  if (loggingOut.value) return
  loggingOut.value = true
  try {
    await logout()
    await router.push({ name: 'home' })
  } finally {
    loggingOut.value = false
  }
}
</script>

<template>
  <div v-if="showChrome" class="app-layout">
    <AppTopbar :logging-out="loggingOut" @logout="handleLogout" />
    <RecordEntry />
    <main class="app-main">
      <router-view />
    </main>
  </div>
  <div v-else-if="isBare" class="app-bare">
    <router-view />
  </div>
  <div v-else class="app--plain">
    <router-view />
  </div>
</template>