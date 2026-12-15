import { reactive } from 'vue'
import { setCalendarNoticeDismissed } from '@/components/sips/calendarNotice'

import {
  fetchMe,
  login as loginApi,
  loginWithApple as loginAppleApi,
  loginWithGoogle as loginGoogleApi,
  logout as logoutApi,
  type AppleFullName,
  type User,
} from '@/api/auth'

/**
 * 极简的登录状态管理（无需引入 Pinia）：
 * - `user` 为空表示未登录
 * - `loaded` 避免重复请求 /auth/me/
 */
export const session = reactive<{
  user: User | null
  loaded: boolean
}>({
  user: null,
  loaded: false,
})

export async function loadSession(force = false): Promise<void> {
  if (session.loaded && !force) return
  try {
    session.user = (await fetchMe()).user
  } catch {
    session.user = null
  } finally {
    session.loaded = true
  }
}

function startSession(user: User) {
  setCalendarNoticeDismissed(null)
  // 旧版本的持仓视图没有账户标识，不能带入新登录会话。
  try { sessionStorage.removeItem('portfolio-positions-state') } catch { /* 可选缓存 */ }
  session.user = user
  session.loaded = true
}

export async function login(identifier: string, password: string): Promise<void> {
  startSession((await loginApi(identifier, password)).user)
}

export async function logout(): Promise<void> {
  await logoutApi()
  session.user = null
  session.loaded = true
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
