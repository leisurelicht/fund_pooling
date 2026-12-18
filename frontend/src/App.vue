<script setup lang="ts">
import { computed, onBeforeMount, provide, ref, useTemplateRef } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import RecordEntry from '@/components/entry/RecordEntry.vue'
import AppTopbar from '@/components/app/AppTopbar.vue'
import SnapshotRebuildNotice from '@/components/app/SnapshotRebuildNotice.vue'
import BottomTabBar from '@/components/app/BottomTabBar.vue'
import ErrorBanner from '@/components/shared/ErrorBanner.vue'
import { logout, session, setupSessionChecks } from '@/auth/session'
import { setupAppearance } from '@/composables/useAppearance'
import { useMobile } from '@/composables/useMobile'
import { openEntryKey } from '@/composables/useRecordEntry'

onBeforeMount(setupSessionChecks)
onBeforeMount(setupAppearance)
const entry = useTemplateRef('entry')
provide(openEntryKey, () => entry.value?.openEntry())
const mobile = useMobile()
const route = useRoute()
const router = useRouter()
const showChrome = computed(() => !route.meta.public && route.meta.bare !== true)
const isBare = computed(() => route.meta.bare === true)
const loggingOut = ref(false)
const logoutError = ref('')

function reloadPage() {
  window.location.reload()
}

async function handleLogout() {
  if (loggingOut.value) return
  const owner = session.user
  loggingOut.value = true
  logoutError.value = ''
  try {
    await logout()
    await router.replace({ name: 'login' })
  } catch {
    if (session.changed || (session.user && session.user !== owner)) return
    if (session.user) logoutError.value = '无法确认退出结果，请重试退出登录。'
    else window.location.replace(router.resolve({ name: 'login' }).href)
  } finally {
    loggingOut.value = false
  }
}
</script>

<template>
  <main v-if="session.changed" class="session-changed">
    <section class="panel" role="alert">
      <h1>登录账号已变化</h1>
      <p>此页面已停止读写。请刷新页面，确认当前账号后再操作。</p>
      <button type="button" class="primary-button" @click="reloadPage">刷新页面</button>
    </section>
  </main>
  <div v-else-if="showChrome && session.user" :key="session.user.id" class="app-layout">
    <AppTopbar :mobile="mobile" :logging-out="loggingOut" @logout="handleLogout" />
    <RecordEntry ref="entry" />
    <main class="app-main">
      <ErrorBanner class="logout-error" :message="logoutError" @dismiss="logoutError = ''">
        <button class="ghost-button" type="button" @click="handleLogout">重试退出</button>
      </ErrorBanner>
      <SnapshotRebuildNotice />
      <router-view />
    </main>
    <BottomTabBar v-if="mobile" />
  </div>
  <div v-else-if="isBare" class="app-bare">
    <router-view />
  </div>
  <div v-else-if="!showChrome" class="app--plain">
    <router-view />
  </div>
</template>

<style scoped>
.session-changed {
  display: grid;
  min-height: 100dvh;
  place-items: center;
  padding: 20px;
}
.session-changed h1 { margin: 0; font-size: 22px; }
.session-changed p { margin: 12px 0 20px; }

/* 顶栏随滚动保留，退出失败的提示也应在当前视口可见。 */
.logout-error {
  position: fixed;
  inset: 112px 16px auto;
  z-index: 101;
  width: fit-content;
  margin-inline: auto;
}
</style>
