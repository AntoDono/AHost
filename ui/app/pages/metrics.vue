<script setup lang="ts">
import type { BarRow } from '~/components/BarList.vue'

const api = useApi()
const metrics = ref<JobMetrics | null>(null)
const report = ref<MetricsReport | null>(null)
const error = ref('')
const span = ref<WindowName>('7d')

const SPANS: { value: WindowName, label: string, text: string }[] = [
  { value: '24h', label: '24 hours', text: 'in the last 24 hours' },
  { value: '7d', label: '7 days', text: 'in the last 7 days' },
  { value: '30d', label: '30 days', text: 'in the last 30 days' },
  { value: 'all', label: 'All time', text: 'so far' },
]
const when = computed(() => SPANS.find(s => s.value === span.value)!.text)

let timer: ReturnType<typeof setTimeout> | undefined
let left = false
async function load() {
  if (!document.hidden) {
    try {
      const m = await api<JobMetrics>('/api/job-metrics')
      metrics.value = m
      if (m.state !== 'reading') report.value = m.report
      error.value = ''
    } catch (e) {
      error.value = apiError(e)
    }
  }
  if (!left) timer = setTimeout(load, metrics.value?.state === 'reading' && !error.value ? 300 : 10000)
}
onMounted(load)
onBeforeUnmount(() => {
  left = true
  clearTimeout(timer)
})

const w = computed(() => report.value?.windows[span.value] ?? null)
const mostQueued = computed(() => Math.max(1, ...(w.value?.types ?? []).map(t => t.queued)))
const whole = (n: number) => n.toLocaleString('en-US')
const share = (n: number, of: number) => of ? `${(100 * n / of).toFixed(n / of < 0.1 ? 1 : 0)}%` : '0%'
const plural = (n: number, one: string) => `${whole(n)} ${one}${n === 1 ? '' : 's'}`

const browserRows = computed<BarRow[]>(() => (w.value?.browser_types ?? []).map(b => ({
  key: b.job_type, label: b.job_type, note: b.failed ? `${whole(b.failed)} failed` : '',
  size: b.ok + b.failed, value: whole(b.ok + b.failed), hint: `${share(b.ok + b.failed, w.value!.browser)} of the work done in a browser`,
})))
const failureRows = computed<BarRow[]>(() => (w.value?.failures ?? []).map(f => ({
  key: f.code, label: f.code, size: f.count, value: whole(f.count), hint: `${share(f.count, w.value!.failed)} of all failures`,
})))
const busy = computed(() => (w.value?.places ?? []).reduce((n, p) => n + p.busy_seconds, 0))
const placeRows = computed<BarRow[]>(() => (w.value?.places ?? []).map(p => ({
  key: `${p.machine}/${p.card}`, label: p.machine, note: `${p.card}, ${plural(p.runs, 'job')}${p.failed ? `, ${whole(p.failed)} failed` : ''}`,
  size: p.busy_seconds, value: duration(p.busy_seconds), hint: `${share(p.busy_seconds, busy.value)} of all job time`,
})))
</script>

<template>
  <div class="max-w-6xl mx-auto space-y-6">
    <header class="flex flex-wrap items-end gap-4 justify-between">
      <div>
        <h1 class="silk text-3xl text-highlighted">Metrics</h1>
        <p v-if="w" class="text-sm text-muted mt-1">
          {{ plural(w.queued, 'job') }} queued and {{ whole(w.browser) }} done in a browser {{ when }}
        </p>
      </div>
      <nav v-if="report" class="flex flex-wrap gap-1" aria-label="Time span">
        <UButton
          v-for="s in SPANS" :key="s.value" size="sm" color="neutral" :variant="span === s.value ? 'soft' : 'ghost'"
          :class="span === s.value ? 'text-highlighted' : 'text-muted'" :aria-pressed="span === s.value"
          :label="s.label" @click="span = s.value"
        />
      </nav>
    </header>

    <UAlert v-if="error" color="error" variant="soft" icon="i-lucide-triangle-alert" title="Can't load the metrics" :description="error" />
    <UAlert
      v-if="metrics?.state === 'off'" color="neutral" variant="soft" icon="i-lucide-power-off" title="Job metrics are off on this server"
      description="Set events_file under [jobs] in AHost's config to the file your program writes job events to."
    />
    <UAlert
      v-else-if="metrics?.state === 'missing'" color="neutral" variant="soft" icon="i-lucide-file-question" title="No events yet"
      description="The events file doesn't exist. The numbers show up here once the program that writes it reports its first job."
    />
    <UAlert v-else-if="metrics?.state === 'error'" color="error" variant="soft" icon="i-lucide-triangle-alert" title="Can't read the events file" :description="metrics.detail" />

    <div v-if="metrics?.state === 'reading'" class="rounded-lg border border-default bg-[var(--ah-panel)] p-4" role="status">
      <div class="flex justify-between text-sm">
        <span>Reading the events file</span><span class="data">{{ Math.round(metrics.progress * 100) }}%</span>
      </div>
      <div class="h-1.5 mt-2 rounded bg-[var(--ah-rule)] overflow-hidden"><div class="h-full bg-primary" :style="{ width: `${metrics.progress * 100}%` }" /></div>
    </div>
    <div v-else-if="!metrics && !error" class="grid gap-3 grid-cols-2 lg:grid-cols-4">
      <div v-for="i in 4" :key="i" class="h-[6.5rem] rounded-lg border border-default bg-[var(--ah-panel)] animate-pulse" />
    </div>

    <template v-if="report && w">
      <section class="grid gap-3 grid-cols-2 lg:grid-cols-4" aria-label="Summary">
        <div class="rounded-lg border border-default bg-[var(--ah-panel)] p-4">
          <div class="silk text-xs text-muted">Waiting now</div>
          <div class="font-mono text-2xl text-highlighted mt-1">{{ whole(report.waiting) }}</div>
          <div class="data text-xs text-muted">{{ whole(report.running) }} running</div>
          <UTooltip v-if="report.silent" text="Queued or started over 24 hours ago, and nothing was heard since">
            <span tabindex="0" class="data text-xs text-muted underline decoration-dotted underline-offset-2">{{ whole(report.silent) }} went silent</span>
          </UTooltip>
        </div>
        <div class="rounded-lg border border-default bg-[var(--ah-panel)] p-4">
          <div class="silk text-xs text-muted">Wait, median</div>
          <div class="font-mono text-2xl text-highlighted mt-1">{{ duration(w.wait.median) }}</div>
          <div class="data text-xs text-muted">95% within {{ duration(w.wait.p95) }}</div>
        </div>
        <div class="rounded-lg border border-default bg-[var(--ah-panel)] p-4">
          <div class="silk text-xs text-muted">Run time, median</div>
          <div class="font-mono text-2xl text-highlighted mt-1">{{ duration(w.run.median) }}</div>
          <div class="data text-xs text-muted">95% within {{ duration(w.run.p95) }}</div>
        </div>
        <div class="rounded-lg border border-default bg-[var(--ah-panel)] p-4">
          <div class="silk text-xs text-muted">Failed</div>
          <div class="font-mono text-2xl text-highlighted mt-1">{{ share(w.failed, w.finished) }}</div>
          <div class="data text-xs text-muted">{{ whole(w.failed) }} of {{ whole(w.finished) }} finished</div>
        </div>
      </section>

      <section class="rounded-lg border border-default bg-[var(--ah-panel)] p-4" aria-label="Job types">
        <div class="flex flex-wrap items-baseline justify-between gap-x-4 mb-1">
          <h2 class="silk text-sm text-muted">Job types</h2>
          <span v-if="w.types.length" class="text-xs text-muted">Median, and below it the time 95% of jobs stayed within</span>
        </div>
        <table v-if="w.types.length" class="w-full text-sm">
          <thead class="text-muted text-xs">
            <tr>
              <th class="text-left py-2 font-medium">Type</th>
              <th class="text-right py-2 pl-2 font-medium">Queued</th>
              <th class="text-right py-2 pl-2 font-medium">Wait</th>
              <th class="text-right py-2 pl-2 font-medium">Run time</th>
              <th class="text-right py-2 pl-2 font-medium">Failed</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="t in w.types" :key="t.job_type" class="border-t border-default align-top">
              <td class="py-2 w-[34%] md:w-1/2 max-w-0">
                <span class="block font-medium break-words">{{ t.job_type }}</span>
                <UTooltip :text="`${share(t.queued, w.queued)} of everything queued`">
                  <div class="h-1.5 mt-1.5 rounded bg-[var(--ah-rule)]/60 overflow-hidden">
                    <div class="h-full rounded bg-primary" :style="{ width: `${(t.queued / mostQueued) * 100}%` }" />
                  </div>
                </UTooltip>
              </td>
              <td class="py-2 pl-2 data text-right">{{ whole(t.queued) }}</td>
              <td v-for="(s, i) in [t.wait, t.run]" :key="i" class="py-2 pl-2 data text-right whitespace-nowrap">
                {{ duration(s.median) }}<span v-if="s.count" class="block text-xs text-muted">{{ duration(s.p95) }}</span>
              </td>
              <td class="py-2 pl-2 data text-right" :class="t.failed ? 'text-[var(--ah-fault)]' : 'text-dimmed'">{{ whole(t.failed) }}</td>
            </tr>
          </tbody>
        </table>
        <p v-else class="text-sm text-dimmed mt-2">Nothing was queued {{ when }}.</p>
      </section>

      <div class="grid gap-3 md:grid-cols-2 lg:grid-cols-3 items-start">
        <BarList title="Done in a browser" :rows="browserRows" :empty="`Nothing ${when}.`" />
        <BarList title="Failures by code" :rows="failureRows" :empty="`No failures ${when}.`" fault />
        <BarList title="Time per machine and card" :rows="placeRows" :empty="`No job finished ${when}.`" />
      </div>

      <p class="text-xs text-muted">
        {{ plural(report.events, 'event') }} read<template v-if="report.skipped">, {{ plural(report.skipped, 'line') }} skipped because they don't match the format</template>.
        Events say nothing about people or their files. Work done in a browser never reached this server.
      </p>
    </template>
  </div>
</template>
