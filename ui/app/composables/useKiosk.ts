export function useKiosk() {
  const route = useRoute()
  const router = useRouter()
  const kiosk = computed(() => route.query.kiosk === '1')

  function resize() {
    document.documentElement.style.fontSize = kiosk.value
      ? `${Math.max(16, Math.min(window.innerWidth / 105, window.innerHeight / 58))}px`
      : ''
  }
  async function enter() {
    await router.replace({ query: { ...route.query, kiosk: '1' } })
    await document.documentElement.requestFullscreen?.().catch(() => {})
  }
  async function leave() {
    if (document.fullscreenElement) await document.exitFullscreen().catch(() => {})
    await router.replace({ query: { ...route.query, kiosk: undefined } })
  }
  function onFullscreen() {
    if (!document.fullscreenElement && kiosk.value) leave()
  }
  function onKey(e: KeyboardEvent) {
    if (e.key === 'Escape' && kiosk.value) leave()
  }

  watch(kiosk, resize)
  onMounted(() => {
    resize()
    window.addEventListener('resize', resize)
    window.addEventListener('keydown', onKey)
    document.addEventListener('fullscreenchange', onFullscreen)
  })
  onBeforeUnmount(() => {
    document.documentElement.style.fontSize = ''
    window.removeEventListener('resize', resize)
    window.removeEventListener('keydown', onKey)
    document.removeEventListener('fullscreenchange', onFullscreen)
  })
  return { kiosk, enter, leave }
}
