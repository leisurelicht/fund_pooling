import { onScopeDispose, ref } from 'vue'

/** 与页面样式使用同一个移动端断点，仅在跨越断点时更新。 */
export function useMobile() {
  const media = typeof window !== 'undefined' && window.matchMedia('(max-width: 768px)')
  const mobile = ref(media && media.matches)
  if (media) {
    const update = () => { mobile.value = media.matches }
    media.addEventListener('change', update)
    onScopeDispose(() => media.removeEventListener('change', update))
  }
  return mobile
}
