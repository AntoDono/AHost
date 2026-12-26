const POLL_MS = 1000
const LAG_S = 1.5

export function useLive() {
  const api = useApi()
  const view = shallowRef<LiveView | null>(null)
  const history = shallowRef<LiveHistory>({ at: [], machines: {} })
  const error = ref('')
  let clockOffset = 0

  function append(next: LiveView) {
    const old = history.value
    const keep = old.at.findIndex(t => t > next.now - next.window - 75)
    const from = keep < 0 ? old.at.length : keep
    const at = [...old.at.slice(from), ...next.history.at]
    const machines: LiveHistory['machines'] = {}
    for (const m of next.machines) {
      const before = old.machines[m.key] ?? {}
      const after = next.history.machines[m.key] ?? {}
      const series: Record<string, (number | null)[]> = {}
      for (const name of new Set([...Object.keys(before), ...Object.keys(after)])) {
        series[name] = [
          ...(before[name]?.slice(from) ?? Array(old.at.length - from).fill(null)),
          ...(after[name] ?? Array(next.history.at.length).fill(null)),
        ]
      }
      machines[m.key] = series
    }
    history.value = { at, machines }
  }

  let loading = false
  async function load() {
    if (loading || document.hidden) return
    loading = true
    try {
      const next = await api<LiveView>('/api/live', { query: { since: history.value.at.at(-1) ?? 0 }, timeout: 8000 })
      clockOffset = next.now - performance.now() / 1000
      append(next)
      view.value = next
      error.value = ''
    } catch (e) {
      error.value = (e as { response?: unknown }).response ? apiError(e) : 'The AHost server does not answer.'
    } finally {
      loading = false
    }
  }

  onMounted(() => {
    load()
    const t = setInterval(load, POLL_MS)
    document.addEventListener('visibilitychange', load)
    onBeforeUnmount(() => {
      clearInterval(t)
      document.removeEventListener('visibilitychange', load)
    })
  })

  const edge = () => performance.now() / 1000 + clockOffset - LAG_S
  return { view, history, error, edge }
}
