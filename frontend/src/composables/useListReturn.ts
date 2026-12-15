import { onBeforeUnmount, onBeforeUpdate, onMounted, onUpdated, watch, watchPostEffect, type Ref } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { session } from '@/auth/session'

type Scroller = Readonly<Ref<HTMLElement | null>>
type Snapshot = Record<string, unknown>
// undefined 表示本表首轮尚未结束，true / false 表示原页可用 / 已失效或出错。
type PageStatus = () => boolean | undefined

// 浏览器禁止存储或配额已满时，仍可在当前单页应用内返回刚离开的列表。
let fallback: { key: string; value: Snapshot } | undefined

function read(key: string): Snapshot | undefined {
  if (fallback?.key === key) return fallback.value
  try {
    const raw = sessionStorage.getItem(key)
    const data = raw && JSON.parse(raw)
    if (data && typeof data === 'object' && !Array.isArray(data)) return data
  } catch { /* 无缓存时仍按 URL 加载 */ }
}

function offset(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : 0
}

/**
 * 同一列表可能在历史栈中多次出现。按用户和历史条目隔离，且只在 URL 仍匹配时恢复。
 * 记录离开前的位置，因为浏览器前进/后退触发路由守卫时 history 已指向目标。
 */
export function useListReturn(
  name: 'positions' | 'transactions', table: Scroller, extra: () => Snapshot, pending?: Scroller,
) {
  const route = useRoute()
  const history = useRouter().options.history
  const owner = session.user?.id
  const base = `portfolio-${name}-state`
  let key = ''
  // 在路由 afterEach 写入条目标识后更新，同一列表内改变 URL 不会重新挂载组件。
  watch(() => route.fullPath, () => {
    key = `${base}:${owner}:${history.state.listEntry}`
  }, { immediate: true })

  const cached = read(key)
  let saved = cached?.fullPath === route.fullPath ? cached : undefined
  if (name === 'positions' && owner != null) {
    // 旧版使用全局键，读取一次后即移除，防止后续登录用户继承。
    const legacy = read(base)
    if (legacy) {
      try { sessionStorage.removeItem(base) } catch { /* 可选缓存 */ }
      if (legacy.owner == null || legacy.owner === owner) saved ??= legacy
    }
  }

  onMounted(() => {
    onBeforeRouteLeave((_to, from) => {
      if (owner == null || owner !== session.user?.id) return
      const value = {
        ...extra(), fullPath: from.fullPath,
        scrollTop: window.scrollY,
        tableScrollTop: table.value?.scrollTop,
        tableScrollLeft: table.value?.scrollLeft,
        pendingScrollLeft: pending?.value?.scrollLeft,
      }
      try {
        sessionStorage.setItem(key, JSON.stringify(value))
        if (fallback?.key === key) fallback = undefined
      } catch {
        fallback = { key, value }
      }
    })
  })

  function restoreWhenReady(main: PageStatus, secondary?: PageStatus) {
    if (!saved) return
    const snapshot = saved
    let mainValid: boolean | undefined
    let pendingValid = secondary ? undefined : false
    let complete = false
    let moved = false
    let lastTop: number
    function detectScroll() {
      if (!complete && window.scrollY !== lastTop) moved = true
    }
    // 在 DOM 更新前检查尚未派发的滚动，更新后重新记录基准，排除内容高度变化引起的自然位移。
    onBeforeUpdate(detectScroll)
    onUpdated(() => { if (!complete) lastTop = window.scrollY })
    onBeforeUnmount(() => window.removeEventListener('scroll', detectScroll))
    onMounted(() => {
      lastTop = window.scrollY
      window.addEventListener('scroll', detectScroll)
      watchPostEffect(() => {
        if (complete || owner !== session.user?.id) return
        // 两表各自只消费首轮结果，先出错的表在另一张表等待期间重试也不会重新获得恢复机会。
        if (mainValid === undefined) {
          mainValid = main()
          if (mainValid && table.value) {
            table.value.scrollTop = offset(snapshot.tableScrollTop)
            table.value.scrollLeft = offset(snapshot.tableScrollLeft)
          }
        }
        if (pendingValid === undefined) {
          pendingValid = secondary?.()
          if (pendingValid && pending?.value) pending.value.scrollLeft = offset(snapshot.pendingScrollLeft)
        }
        if (mainValid === undefined || pendingValid === undefined) return
        complete = true
        window.removeEventListener('scroll', detectScroll)
        if (!moved && (mainValid || pendingValid)) window.scrollTo(0, offset(snapshot.scrollTop))
      })
    })
  }

  return { saved, restoreWhenReady }
}
