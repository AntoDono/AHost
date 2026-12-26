<script setup lang="ts">
const props = defineProps<{ view: LiveView, kiosk: boolean }>()

const LABEL: Record<RunState, string> = { waiting: 'Waiting', running: 'Running', done: 'Done', failed: 'Failed', cancelled: 'Cancelled' }
const LED: Record<RunState, string> = { waiting: 'unhealthy', running: 'running', done: 'stopped', failed: 'failed', cancelled: 'stopped' }
const summary = computed(() => (['running', 'waiting', 'failed'] as const)
  .map(s => [props.view.counts[s] ?? 0, s] as const)
  .filter(([n, s]) => n || s !== 'failed').map(([n, s]) => `${n} ${s}`).join(', '))

function where(r: LiveRun) {
  if (!r.machine) return 'no machine yet'
  return r.gpus.length ? `${r.machine}, GPU ${r.gpus.join(', ')}` : r.machine
}
const seconds = (from: string, to: string | null) =>
  Math.max(0, Math.floor((to ? Date.parse(to) / 1000 : props.view.now) - Date.parse(from) / 1000))
function time(r: LiveRun) {
  if (r.state === 'waiting') return `for ${ago(seconds(r.submitted, null))}`
  if (!r.started) return 'never started'
  return `${r.finished ? 'took' : 'for'} ${ago(seconds(r.started, r.finished))}`
}
const ended = (r: LiveRun) => r.finished ? `${ago(seconds(r.finished, null))} ago` : ''
</script>

<template>
  <section class="machine-panel" aria-label="Job queue">
    <header class="flex flex-wrap items-baseline gap-x-3 px-4 py-2.5">
      <h2 class="silk text-sm text-[var(--ah-queue)]">Queue</h2>
      <span v-if="view.jobs === 'ok' || view.runs.length" class="text-sm text-muted tabular-nums">{{ summary }}</span>
      <span v-if="view.queue_note" class="text-sm text-[var(--ah-warm)]">{{ view.queue_note }}</span>
      <NuxtLink v-if="!kiosk" to="/queue" class="ml-auto text-sm text-primary hover:underline focus-visible:outline-2 focus-visible:outline-primary">Open the queue</NuxtLink>
    </header>
    <p v-if="view.jobs === 'off'" class="border-t border-default px-4 py-4 text-sm text-muted">Jobs are off on this server. Set enabled = true under [jobs] in AHost's config to queue runs.</p>
    <p v-else-if="view.jobs === 'stale' && !view.runs.length" class="border-t border-default px-4 py-4 text-sm text-muted">The queue shows up here once Nomad answers. AHost keeps trying.</p>
    <p v-else-if="!view.runs.length" class="border-t border-default px-4 py-4 text-sm text-muted">Nothing is queued, and Nomad remembers no finished run. <template v-if="!kiosk">Submit a job from the queue page.</template></p>
    <ul v-else-if="kiosk" class="queue-list">
      <li v-for="r in view.runs" :key="r.id" :class="{ 'text-muted': r.finished }">
        <span class="led !size-2 self-center" :data-state="LED[r.state]" />
        <span class="font-medium truncate" :class="{ 'text-highlighted': !r.finished }">{{ r.job }}</span>
        <span class="text-right tabular-nums whitespace-nowrap">{{ time(r) }}</span>
        <span class="col-start-2 text-sm text-muted truncate">{{ LABEL[r.state] }}<template v-if="r.machine"> on {{ where(r) }}</template></span>
        <span class="text-right text-sm text-muted tabular-nums whitespace-nowrap">{{ r.finished ? ended(r) : `priority ${r.priority}` }}</span>
      </li>
    </ul>
    <table v-else class="queue-table">
      <thead>
        <tr><th>State</th><th>Job</th><th class="max-sm:hidden">Where</th><th>Time</th><th class="max-xl:hidden">Finished</th><th class="max-lg:hidden text-right">Priority</th></tr>
      </thead>
      <tbody>
        <tr v-for="r in view.runs" :key="r.id" :class="{ 'text-muted': r.finished }">
          <td><span class="inline-flex items-center gap-2 whitespace-nowrap"><span class="led !size-2" :data-state="LED[r.state]" />{{ LABEL[r.state] }}<span v-if="r.state === 'failed' && r.exit_code != null" class="text-muted max-sm:hidden">exit {{ r.exit_code }}</span></span></td>
          <td class="w-2/5 max-w-0 truncate">
            <NuxtLink :to="{ path: '/queue', query: { run: r.id } }" :title="r.id" class="font-medium hover:underline focus-visible:outline-2 focus-visible:outline-primary" :class="{ 'text-highlighted': !r.finished }">{{ r.job }}</NuxtLink>
            <span class="ml-2 text-dimmed tabular-nums max-lg:hidden">{{ r.id.slice(r.job.length + 1) }}</span>
          </td>
          <td class="max-sm:hidden whitespace-nowrap">{{ where(r) }}</td>
          <td class="tabular-nums whitespace-nowrap">{{ time(r) }}</td>
          <td class="tabular-nums whitespace-nowrap max-xl:hidden">{{ ended(r) }}</td>
          <td class="tabular-nums text-right max-lg:hidden">{{ r.priority }}</td>
        </tr>
      </tbody>
    </table>
  </section>
</template>
