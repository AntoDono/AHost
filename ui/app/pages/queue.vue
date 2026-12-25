<script setup lang="ts">
const api = useApi()
const toast = useToast()
const route = useRoute()
const view = ref<JobsView | null>(null)
const error = ref('')
const filter = ref<'all' | RunState>('all')
const spec = ref<string | undefined>(undefined)
const submitting = ref(false)
const busy = ref<Record<string, string | null>>({})
const confirmCancel = ref<Run | null>(null)
const selected = ref<string | null>(null)
const drawerOpen = ref(false)

let loadSeq = 0
let loading = false
async function load() {
  const seq = ++loadSeq
  loading = true
  try {
    const v = await api<JobsView>('/api/jobs')
    if (seq !== loadSeq) return
    view.value = v
    error.value = ''
  } catch (e) {
    if (seq === loadSeq) error.value = apiError(e)
  } finally {
    if (seq === loadSeq) loading = false
  }
}
onMounted(() => {
  load()
  const t = setInterval(() => { if (!document.hidden && !loading) load() }, 2500)
  onBeforeUnmount(() => clearInterval(t))
})

const STATES: RunState[] = ['waiting', 'running', 'done', 'failed', 'cancelled']
const LABEL: Record<RunState, string> = { waiting: 'Waiting', running: 'Running', done: 'Done', failed: 'Failed', cancelled: 'Cancelled' }
const LED: Record<RunState, string> = { waiting: 'unhealthy', running: 'running', done: 'stopped', failed: 'failed', cancelled: 'stopped' }
const ORDER: Record<RunState, number> = { running: 0, waiting: 1, failed: 2, done: 3, cancelled: 4 }

const runs = computed(() => [...(view.value?.runs ?? [])]
  .sort((a, b) => ORDER[a.state] - ORDER[b.state] || b.submitted.localeCompare(a.submitted)))
const shown = computed(() => runs.value.filter(r => filter.value === 'all' || r.state === filter.value))
const count = (s: RunState) => runs.value.filter(r => r.state === s).length
const tabs = computed(() => [{ label: `All ${runs.value.length}`, value: 'all' },
  ...STATES.map(s => ({ label: `${LABEL[s]} ${count(s)}`, value: s }))])
const specItems = computed(() => (view.value?.specs ?? []).map(s => ({ label: s, value: s })))
const selectedRun = computed(() => runs.value.find(r => r.id === selected.value) ?? null)

let linkedRun = ''
watch([() => route.query.run, view], () => {
  const q = route.query.run
  if (typeof q !== 'string' || linkedRun === q || !view.value) return
  linkedRun = q
  const r = view.value.runs.find(x => x.id === q) ?? view.value.runs.find(x => x.job === q && x.state === 'running')
  if (r) open(r.id)
}, { immediate: true })

function open(id: string) {
  selected.value = id
  drawerOpen.value = true
}
function onRowClick(e: MouseEvent, id: string) {
  if ((e.target as HTMLElement).closest('button') || window.getSelection()?.toString()) return
  open(id)
}

function stamp(ts: string | null) {
  if (!ts) return '–'
  const d = new Date(ts)
  return d.toLocaleTimeString([], { hour12: false, hour: '2-digit', minute: '2-digit' })
    + (Date.now() - d.getTime() > 86400000 ? ` ${d.toLocaleDateString([], { month: 'short', day: 'numeric' })}` : '')
}
function elapsed(from: string, to: string | null) {
  return ago(Math.max(0, Math.floor(((to ? Date.parse(to) : Date.now()) - Date.parse(from)) / 1000)))
}
function took(r: Run) {
  if (!r.started) return r.state === 'waiting' ? `waiting ${elapsed(r.submitted, null)}` : '–'
  return elapsed(r.started, r.finished)
}
function outcome(r: Run) {
  if (r.state === 'done' || r.state === 'failed') return r.exit_code == null ? LABEL[r.state] : `${LABEL[r.state]} · exit ${r.exit_code}`
  return LABEL[r.state]
}
const live = (r: Run) => r.state === 'waiting' || r.state === 'running'

async function submit() {
  if (!spec.value) return
  submitting.value = true
  try {
    const r = await api<Run>('/api/jobs', { method: 'POST', body: { name: spec.value } })
    toast.add({ title: `Queued ${r.id}`, color: 'success' })
    filter.value = 'all'
    await load()
  } catch (e) {
    toast.add({ title: `Submit failed: ${spec.value}`, description: apiError(e), color: 'error' })
  } finally {
    submitting.value = false
  }
}

async function act(r: Run, action: 'cancel' | 'retry') {
  confirmCancel.value = null
  busy.value[r.id] = action
  try {
    const out = await api<Run | { ok: boolean }>(`/api/jobs/${r.id}/${action}`, { method: 'POST' })
    await load()
    if (action === 'retry' && 'id' in out) {
      toast.add({ title: `Queued ${out.id}`, description: `Retry of ${r.id}`, color: 'success' })
      open(out.id)
    } else toast.add({ title: `Cancelled ${r.id}`, color: 'success' })
  } catch (e) {
    toast.add({ title: `${action === 'cancel' ? 'Cancel' : 'Retry'} failed: ${r.id}`, description: apiError(e), color: 'error' })
  } finally {
    busy.value[r.id] = null
  }
}

const kind = ref<'stdout' | 'stderr'>('stdout')
const logText = ref('')
const logLoading = ref(false)
const logError = ref('')
const follow = ref(true)
const box = ref<HTMLElement | null>(null)
const logTabs = [{ label: 'stdout', value: 'stdout' }, { label: 'stderr', value: 'stderr' }]

let logSeq = 0
async function loadLogs() {
  const seq = ++logSeq
  const r = selectedRun.value
  logLoading.value = false
  if (!r || !drawerOpen.value || r.state === 'waiting') return
  logLoading.value = true
  try {
    const { text } = await api<{ text: string }>(`/api/jobs/${r.id}/logs`, { params: { kind: kind.value } })
    if (seq !== logSeq) return
    const b = box.value
    const stick = !logText.value || !b || b.scrollHeight - b.scrollTop - b.clientHeight < 60
    logText.value = text
    logError.value = ''
    if (stick) nextTick(() => { if (box.value) box.value.scrollTop = box.value.scrollHeight })
  } catch (e) {
    if (seq === logSeq) logError.value = apiError(e)
  } finally {
    if (seq === logSeq) logLoading.value = false
  }
}
watch([selected, kind, drawerOpen], () => { logText.value = ''; logError.value = '' })
watch([selected, kind, drawerOpen, () => selectedRun.value?.state], loadLogs)
onMounted(() => {
  const t = setInterval(() => { if (!document.hidden && follow.value && !logLoading.value && selectedRun.value?.state === 'running') loadLogs() }, 4000)
  onBeforeUnmount(() => clearInterval(t))
})

async function copy() {
  try {
    await navigator.clipboard.writeText(logText.value)
    toast.add({ title: `Copied ${kind.value}`, color: 'neutral' })
  } catch {
    toast.add({ title: 'Copy failed: the browser blocked clipboard access', color: 'error' })
  }
}
function download() {
  const a = document.createElement('a')
  a.href = URL.createObjectURL(new Blob([logText.value], { type: 'text/plain' }))
  a.download = `${selected.value}-${kind.value}.log`
  a.click()
  URL.revokeObjectURL(a.href)
}
</script>

<template>
  <div class="max-w-6xl mx-auto space-y-6">
    <header class="flex flex-wrap items-end gap-4 justify-between">
      <div>
        <h1 class="silk text-3xl text-highlighted">Queue</h1>
        <p v-if="view?.enabled" class="text-sm text-muted mt-1">
          {{ count('running') }} running · {{ count('waiting') }} waiting
          <template v-if="count('failed')"> · <span class="text-[var(--ah-fault)]">{{ count('failed') }} failed</span></template>
        </p>
      </div>
      <form v-if="view?.enabled" class="flex gap-2 w-full sm:w-auto" @submit.prevent="submit">
        <USelect v-model="spec" :items="specItems" placeholder="Pick a job" icon="i-lucide-file-box" class="grow sm:w-60" aria-label="Job manifest" />
        <UButton type="submit" icon="i-lucide-play" label="Submit" :disabled="!spec" :loading="submitting" />
      </form>
    </header>

    <UAlert v-if="error" color="error" variant="soft" icon="i-lucide-triangle-alert" title="Can't reach the job scheduler" :description="error" />
    <UAlert
      v-if="view && !view.enabled" color="neutral" variant="soft" icon="i-lucide-power-off" title="Jobs are off on this server"
      description="Set enabled = true under [jobs] in AHost's config, then put job manifests in the jobs folder next to the app manifests."
    />
    <UAlert v-for="(err, name) in view?.invalid ?? {}" :key="name" color="warning" variant="soft" icon="i-lucide-file-warning" :title="`jobs/${name}.toml can't be loaded`" :description="err" />

    <template v-if="view?.enabled">
      <nav class="flex flex-wrap gap-1" aria-label="Filter runs">
        <UButton
          v-for="t in tabs" :key="t.value" size="sm" color="neutral" :variant="filter === t.value ? 'soft' : 'ghost'"
          :class="filter === t.value ? 'text-highlighted' : 'text-muted'" :aria-pressed="filter === t.value"
          :label="t.label" @click="filter = t.value as typeof filter"
        />
      </nav>

      <section aria-label="Runs" class="space-y-2">
        <article
          v-for="r in shown" :key="r.id"
          class="group cursor-pointer rounded-lg border border-default bg-[var(--ah-panel)] px-3 py-3 md:px-4 transition-[background-color,border-color,box-shadow] duration-150 hover:bg-[var(--ui-bg-elevated)] hover:shadow-sm focus-visible:outline-2 focus-visible:outline-primary"
          tabindex="0"
          :aria-label="`${r.id}: ${LABEL[r.state]}`"
          @click="onRowClick($event, r.id)"
          @keydown.enter.self.prevent="open(r.id)"
        >
          <div class="grid gap-3 md:grid-cols-[minmax(12rem,18rem)_minmax(0,1fr)_auto] md:items-center">
            <div class="flex items-center gap-3 min-w-0">
              <span class="led" :data-state="LED[r.state]" :class="{ pulsing: busy[r.id] }" />
              <span class="min-w-0">
                <span class="block font-medium text-highlighted truncate data !text-sm">{{ r.id }}</span>
                <span class="block text-xs truncate" :class="r.state === 'failed' ? 'text-[var(--ah-fault)]' : 'text-muted'">{{ outcome(r) }}</span>
              </span>
            </div>
            <div class="flex flex-wrap items-center gap-1.5 min-w-0">
              <span class="jack" :title="`Priority ${r.priority}`">p{{ r.priority }}</span>
              <span class="jack truncate" :class="r.machine ? '' : 'text-dimmed'">{{ r.machine ?? 'not placed' }}</span>
              <UTooltip v-if="r.gpus.length" :text="r.gpus.join(' · ')">
                <span class="jack !border-[var(--ah-signal)]/60 inline-block">{{ r.gpus.length === 1 ? '1 GPU' : `${r.gpus.length} GPUs` }}</span>
              </UTooltip>
              <span class="data text-xs text-muted ml-1">{{ stamp(r.submitted) }} · {{ took(r) }}</span>
            </div>
            <div class="flex gap-1.5 md:justify-end">
              <UButton size="sm" color="neutral" variant="ghost" icon="i-lucide-scroll-text" aria-label="Logs" @click="open(r.id)" />
              <UButton v-if="live(r)" size="sm" color="neutral" variant="soft" icon="i-lucide-square" label="Cancel" :loading="busy[r.id] === 'cancel'" @click="confirmCancel = r" />
              <UButton v-else size="sm" color="neutral" variant="soft" icon="i-lucide-rotate-cw" label="Retry" :loading="busy[r.id] === 'retry'" @click="act(r, 'retry')" />
            </div>
          </div>
        </article>
        <div v-if="!view.runs.length" class="rounded-lg border border-dashed border-default p-10 text-center text-muted">
          Nothing queued yet. Pick a job above and submit it.
        </div>
        <div v-else-if="!shown.length" class="rounded-lg border border-dashed border-default p-8 text-center text-muted">
          No {{ LABEL[filter as RunState]?.toLowerCase() }} runs.
        </div>
      </section>
    </template>
    <div v-else-if="!view && !error" class="space-y-2">
      <div v-for="i in 5" :key="i" class="h-[4.25rem] rounded-lg border border-default bg-[var(--ah-panel)] animate-pulse" />
    </div>

    <USlideover v-model:open="drawerOpen" side="right" :title="selectedRun?.id" :description="selectedRun ? `Job ${selectedRun.job}` : ''" :ui="{ content: 'max-w-4xl w-full' }">
      <template #body>
        <div v-if="selectedRun" class="flex flex-col gap-4 h-full min-h-0">
          <div class="flex flex-wrap items-center gap-2">
            <span class="led" :data-state="LED[selectedRun.state]" />
            <span class="text-sm">{{ outcome(selectedRun) }}</span>
            <div class="ml-auto flex gap-1.5">
              <UButton v-if="live(selectedRun)" size="sm" color="neutral" variant="soft" icon="i-lucide-square" label="Cancel" :loading="busy[selectedRun.id] === 'cancel'" @click="confirmCancel = selectedRun" />
              <UButton v-else size="sm" color="neutral" variant="soft" icon="i-lucide-rotate-cw" label="Retry" :loading="busy[selectedRun.id] === 'retry'" @click="act(selectedRun, 'retry')" />
            </div>
          </div>
          <dl class="grid grid-cols-[7rem_1fr] gap-y-2 text-sm">
            <dt class="text-muted">Machine</dt><dd class="data">{{ selectedRun.machine ?? 'not placed yet' }}</dd>
            <dt class="text-muted">GPUs</dt>
            <dd class="data break-all">{{ selectedRun.gpus.length ? selectedRun.gpus.join(', ') : 'none' }}</dd>
            <dt class="text-muted">Priority</dt><dd class="data">{{ selectedRun.priority }}</dd>
            <dt class="text-muted">Submitted</dt><dd class="data">{{ stamp(selectedRun.submitted) }}</dd>
            <dt class="text-muted">Started</dt><dd class="data">{{ stamp(selectedRun.started) }}</dd>
            <dt class="text-muted">Finished</dt><dd class="data">{{ stamp(selectedRun.finished) }}<span v-if="selectedRun.started && selectedRun.finished" class="text-muted"> · took {{ took(selectedRun) }}</span></dd>
            <dt class="text-muted">Output</dt><dd class="data break-all">{{ selectedRun.output_dir }}</dd>
          </dl>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <UTabs v-model="kind" :items="logTabs" :content="false" size="sm" variant="link" />
            <div class="flex items-center gap-1">
              <span class="text-xs text-muted mr-2">Last 1 MiB</span>
              <USwitch v-if="selectedRun.state === 'running'" v-model="follow" size="sm" label="Refresh every 4s" class="mr-2" />
              <UButton size="xs" variant="ghost" color="neutral" icon="i-lucide-copy" label="Copy" :disabled="!logText" @click="copy" />
              <UButton size="xs" variant="ghost" color="neutral" icon="i-lucide-download" label="Download" :disabled="!logText" @click="download" />
            </div>
          </div>
          <p v-if="logError" class="text-sm text-[var(--ah-fault)]">{{ logError }}</p>
          <div ref="box" class="flex-1 min-h-[18rem] overflow-auto rounded-md border border-default bg-[#10151a] p-3 font-mono text-[0.78rem] leading-5 whitespace-pre-wrap break-all" role="log" aria-live="off" tabindex="0" :aria-label="`${kind} of ${selectedRun.id}`" :class="kind === 'stderr' && logText ? 'text-[#ffb4ad]' : 'text-[#cdd6de]'">
            <span v-if="selectedRun.state === 'waiting'" class="text-[#7d8894]">Waiting for a machine. Output shows up once the run starts.</span>
            <span v-else-if="logLoading && !logText" class="text-[#7d8894]">Loading…</span>
            <span v-else-if="!logText && !logError" class="text-[#7d8894]">Nothing on {{ kind }}.</span>
            <template v-else>{{ logText }}</template>
          </div>
        </div>
        <p v-else class="text-sm text-muted">{{ selected }} is not in the queue.</p>
      </template>
    </USlideover>

    <UModal :open="!!confirmCancel" :title="`Cancel ${confirmCancel?.id}?`" @update:open="(v) => { if (!v) confirmCancel = null }">
      <template #body>
        <p class="text-sm">
          <template v-if="confirmCancel?.state === 'running'">The container on <span class="data">{{ confirmCancel.machine }}</span> is stopped and its GPUs are freed. Whatever it already wrote to <span class="data">{{ confirmCancel.output_dir }}</span> stays. </template>
          <template v-else>It leaves the queue before it starts. </template>
          You can retry it later.
        </p>
      </template>
      <template #footer>
        <div class="flex justify-end gap-2 w-full">
          <UButton color="neutral" variant="ghost" label="Keep it" @click="confirmCancel = null" />
          <UButton color="error" icon="i-lucide-square" label="Cancel run" @click="act(confirmCancel!, 'cancel')" />
        </div>
      </template>
    </UModal>
  </div>
</template>
