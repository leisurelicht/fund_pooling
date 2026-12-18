import { reactive } from 'vue'
import type { User } from '@/api/auth'

/** 独立于登录操作，让首次会话查询和所有后续请求共用本标签页的账号。 */
export const session = reactive<{
  user: User | null
  loaded: boolean
  changed: boolean
}>({
  user: null,
  loaded: false,
  changed: false,
})
