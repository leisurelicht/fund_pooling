import { onMounted, shallowRef, watch, watchPostEffect } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRouter, type RouteLocationNormalized, type RouterScrollBehavior } from 'vue-router'
import { session } from '@/auth/session'

type Position = NonNullable<Parameters<RouterScrollBehavior>[2]>

// Vue Router 按 position 和 URL 查找历史坐标，新分支可能命中刚被覆盖的旧条目。
// 每个浏览器历史位置最多留一份离页坐标，取出即删除。内存路由没有 position。
const positions = new Map<number | string, { owner: number; entry: string; value: Position }>()
const targets = new WeakMap<RouteLocationNormalized, (position: Position) => void>()

export function restorePageScroll(to: RouteLocationNormalized, saved: Position) {
  const target = targets.get(to)
  if (!target) return saved
  // 加载时从顶部开始，避免继承上一页的位置，也避免浏览器随异步卡片增高调整滚动锚点。
  window.scrollTo(0, 0)
  target(saved)
  return false
}

/** 定投、设置和收益分析首次加载结束后再定位。手动滚动、换页、换账号都会取消本次恢复。 */
export function usePageScroll(loading: () => boolean) {
  const router = useRouter()
  onMounted(() => {
    const page = router.currentRoute.value.name
    const { history } = router.options
    const owner = session.user?.id
    if (owner == null) return
    const target = shallowRef<Position>()
    let save: (() => void) | undefined
    onBeforeRouteLeave(() => save?.())
    onBeforeRouteUpdate(() => save?.())

    // 同一设置页内从补记回执打开重算也会新增历史记录，但不会重新挂载页面。
    watch(router.currentRoute, (route, _previous, onCleanup) => {
      if (route.name !== page) return
      const { scrollOwner, scrollEntry, position } = history.state
      const sameOwner = scrollOwner === owner
      const entry = sameOwner && typeof scrollEntry === 'string'
        ? scrollEntry : crypto.getRandomValues(new Uint32Array(4)).join('-')
      if (!sameOwner || entry !== scrollEntry) {
        // 新账号接管历史条目后立即刷新时，浏览器仍可能把原账号的 scroll 交回路由。
        history.replace(route.fullPath, {
          ...history.state, scrollOwner: owner, scrollEntry: entry, scroll: sameOwner ? history.state.scroll : null,
        })
      }
      // 浏览器前后退时，离页守卫执行前 history 已指向目标，须使用进入时的条目标识。
      const slot = typeof position === 'number' ? position : entry
      const previous = positions.get(slot)
      positions.delete(slot)
      save = () => {
        if (session.user?.id !== owner) return
        positions.set(slot, { owner, entry, value: { left: window.scrollX, top: window.scrollY } })
      }
      targets.set(route, saved => {
        if (!sameOwner) return
        // 刷新页面后内存为空，沿用浏览器随当前历史条目保存的坐标。
        target.value = previous?.owner === owner && previous.entry === entry ? previous.value : saved
      })
      onCleanup(() => {
        save = undefined
        targets.delete(route)
        target.value = undefined
      })
    }, { immediate: true })

    watchPostEffect(onCleanup => {
      const position = target.value
      if (!position) return
      if (session.user?.id !== owner || window.scrollY !== 0) {
        target.value = undefined
        return
      }
      if (loading()) {
        const cancelIfMoved = () => { if (window.scrollY !== 0) target.value = undefined }
        window.addEventListener('scroll', cancelIfMoved)
        onCleanup(() => window.removeEventListener('scroll', cancelIfMoved))
        return
      }
      target.value = undefined
      window.scrollTo(position.left, position.top)
    })
  })
}
