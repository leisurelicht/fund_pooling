import { onScopeDispose } from 'vue'
import { setCalendarNoticeDismissed } from '@/stores/calendarNotice'
import { session } from './state'

import {
  fetchMe,
  login as loginApi,
  loginWithApple as loginAppleApi,
  loginWithGoogle as loginGoogleApi,
  logout as logoutApi,
  type AppleFullName,
  type User,
} from '@/api/auth'

export { session }

let changes: BroadcastChannel | undefined

/**
 * 仅在应用根组件初始化一次。跨页通道和 pageshow 监听随根组件销毁，切换路由时保留。
 * 通知只表示会话有变化，接收方仍用本页的账号编号向服务端验证。
 */
export function setupSessionChecks() {
  function verify() {
    if (!session.user || session.changed) return
    // 复核不替换用户对象。请求层只在服务端明确拒绝原账号时停用页面。
    void fetchMe().catch(() => { /* 网络故障时保留页面和原账号 */ })
  }

  function onPageShow(event: PageTransitionEvent) {
    if (event.persisted) verify()
  }

  try {
    changes = new window.BroadcastChannel('fund-pooling:session')
    changes.onmessage = verify
  } catch { /* 不支持跨页通知时，每次业务请求仍会验证账号 */ }
  window.addEventListener('pageshow', onPageShow)
  onScopeDispose(() => {
    window.removeEventListener('pageshow', onPageShow)
    changes?.close()
    changes = undefined
  })
}

export async function loadSession(force = false): Promise<void> {
  if (session.changed || (session.loaded && !force)) return
  const previous = session.user
  try {
    const { user } = await fetchMe()
    if (!session.changed && session.user === previous) session.user = user
  } catch {
    if (session.user === previous) session.user = null
  } finally {
    session.loaded = true
  }
}

function startSession(user: User) {
  setCalendarNoticeDismissed(null)
  session.user = user
  session.loaded = true
  changes?.postMessage(null)
}

export async function login(identifier: string, password: string): Promise<void> {
  startSession((await loginApi(identifier, password)).user)
}

export async function logout(): Promise<void> {
  await logoutApi()
  session.user = null
  session.loaded = true
  changes?.postMessage(null)
}

export async function loginWithApple(
  idToken: string,
  fullName?: AppleFullName | null,
): Promise<void> {
  startSession((await loginAppleApi(idToken, fullName)).user)
}

export async function loginWithGoogle(credential: string): Promise<void> {
  startSession((await loginGoogleApi(credential)).user)
}
