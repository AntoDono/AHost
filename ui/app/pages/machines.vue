<script setup lang="ts">
const api = useApi()
const { data: overview } = useOverview()
const machines = ref<Machine[] | null>(null)
const jobs = ref<JobsView | null>(null)
const error = ref('')

let loading = false
async function load() {
  if (loading) return
  loading = true
  try {
    const [m, j] = await Promise.all([api<{ machines: Machine[] }>('/api/machines'), api<JobsView>('/api/jobs')])
    machines.value = m.machines
    jobs.value = j
    error.value = ''
  } catch (e) {
    error.value = apiError(e)
  } finally {
    loading = false
  }
}
onMounted(() => {
  load()
  const t = setInterval(() => { if (!document.hidden) load() }, 2500)
  onBeforeUnmount(() => clearInterval(t))
})

const sorted = computed(() => [...(machines.value ?? [])]
  .sort((a, b) => Number(b.ahost) - Number(a.ahost) || Number(b.online) - Number(a.online) || a.name.localeCompare(b.name)))
const allGpus = computed(() => (machines.value ?? []).filter(m => m.online).flatMap(m => m.gpus))
const freeGpus = computed(() => (machines.value ?? []).reduce((n, m) => n + free(m), 0))
const online = computed(() => (machines.value ?? []).filter(m => m.online).length)

const runById = computed(() => new Map((jobs.value?.runs ?? []).map(r => [r.id, r])))
function holderColor(h: Holder) {
  if (!overview.value) return 'var(--ah-dim)'
  return cableColor(h.kind === 'job' ? runById.value.get(h.name)?.job ?? h.name : h.name)
}
function holderLink(h: Holder) {
  return h.kind === 'app' ? { path: '/rack', query: { app: h.name } } : { path: '/queue', query: { run: h.name } }
}
function running(m: Machine) {
  return (jobs.value?.runs ?? []).filter(r => r.state === 'running' && r.machine === m.name).length
}
function free(m: Machine) {
  return m.online && m.eligible ? m.gpus.filter(g => g.healthy && !g.holder).length : 0
}
</script>

<template>
  <div class="max-w-6xl mx-auto space-y-6">
    <header class="flex flex-wrap items-end gap-4 justify-between">
      <div>
        <h1 class="silk text-3xl text-highlighted">Machines</h1>
        <p v-if="machines?.length" class="text-sm text-muted mt-1">
          {{ online }} of {{ machines.length }} online · {{ freeGpus }} of {{ allGpus.length }} GPUs free for jobs
        </p>
      </div>
      <UButton to="/queue" color="neutral" variant="soft" icon="i-lucide-list-ordered" label="Job queue" />
    </header>

    <UAlert v-if="error" color="error" variant="soft" icon="i-lucide-triangle-alert" title="Can't reach the job scheduler" :description="error" />
    <UAlert
      v-if="jobs && !jobs.enabled" color="neutral" variant="soft" icon="i-lucide-power-off" title="Jobs are off on this server"
      description="Set enabled = true under [jobs] in AHost's config to see the machines Nomad schedules on."
    />

    <div v-if="!machines && !error" class="grid gap-3 md:grid-cols-2">
      <div v-for="i in 2" :key="i" class="h-64 rounded-lg border border-default bg-[var(--ah-panel)] animate-pulse" />
    </div>

    <section v-if="sorted.length" class="grid gap-3 md:grid-cols-2" aria-label="Machines">
      <article
        v-for="m in sorted" :key="m.name"
        class="rounded-lg border border-default bg-[var(--ah-panel)] p-4 space-y-4"
        :aria-label="`${m.name}: ${m.online ? 'online' : 'offline'}`"
      >
        <div class="flex items-start gap-3">
          <span class="led mt-1.5" :data-state="m.online ? 'running' : 'failed'" />
          <div class="min-w-0">
            <h2 class="font-medium text-highlighted truncate">{{ m.name }}</h2>
            <div class="text-xs text-muted">
              <span :class="m.online ? '' : 'text-[var(--ah-fault)]'">{{ m.online ? 'Online' : 'Offline' }}</span>
              <template v-if="m.online && !m.eligible"> · <span class="text-[var(--ah-signal)]">not taking new jobs</span></template>
              · <span class="data text-xs">{{ m.address }}</span>
            </div>
          </div>
          <UTooltip v-if="m.ahost" text="AHost runs on this machine. Its app GPU pins apply here.">
            <span class="ml-auto shrink-0 jack !border-primary/60 text-primary inline-flex items-center gap-1.5">
              <span class="grid grid-cols-2 gap-[2px]" aria-hidden="true"><span class="screw !size-1" /><span class="screw !size-1" /><span class="screw !size-1" /><span class="screw !size-1" /></span>AHost
            </span>
          </UTooltip>
        </div>

        <dl class="grid grid-cols-3 gap-2">
          <div class="rounded-md bg-[var(--ah-panel-2)] px-3 py-2">
            <dt class="silk text-xs text-muted">Cores</dt>
            <dd class="font-mono text-base sm:text-lg text-highlighted">{{ m.cores }}</dd>
          </div>
          <div class="rounded-md bg-[var(--ah-panel-2)] px-3 py-2">
            <dt class="silk text-xs text-muted">Memory</dt>
            <dd class="font-mono text-base sm:text-lg text-highlighted whitespace-nowrap">{{ mib(m.memory_mb) }}</dd>
          </div>
          <div class="rounded-md bg-[var(--ah-panel-2)] px-3 py-2">
            <dt class="silk text-xs text-muted">Jobs</dt>
            <dd class="font-mono text-base sm:text-lg text-highlighted">{{ running(m) }}<span class="text-xs text-muted"> running</span></dd>
          </div>
        </dl>

        <div>
          <div class="flex justify-between mb-2">
            <h3 class="silk text-xs text-muted">GPUs</h3>
            <span v-if="m.gpus.length" class="data text-xs text-muted">{{ free(m) }} free</span>
          </div>
          <ul v-if="m.gpus.length" class="space-y-1.5" :class="{ 'opacity-60': !m.online }">
            <li
              v-for="g in m.gpus" :key="g.uuid"
              class="flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-md border border-default px-3 py-2"
            >
              <div class="min-w-0 grow">
                <div class="text-sm font-medium truncate">{{ g.name }}</div>
                <div class="data text-xs text-dimmed truncate" :title="g.uuid">{{ g.uuid }}</div>
              </div>
              <span v-if="!g.healthy" class="inline-flex items-center gap-1.5 text-sm text-[var(--ah-fault)]">
                <UIcon name="i-lucide-triangle-alert" class="size-4" />Unhealthy
              </span>
              <NuxtLink
                v-else-if="g.holder" :to="holderLink(g.holder)"
                class="inline-flex items-center gap-2 rounded-md border pl-1.5 pr-2.5 py-1 text-sm hover:bg-[var(--ah-panel-2)] focus-visible:outline-2 focus-visible:outline-primary"
                :style="{ borderColor: holderColor(g.holder) }"
                :title="g.holder.kind === 'app' ? `Open ${g.holder.name} in the rack` : `Open ${g.holder.name} in the queue`"
              >
                <span class="size-3 rounded-sm" :style="{ background: holderColor(g.holder) }" />
                <span class="font-medium truncate max-w-[12rem]">{{ g.holder.name }}</span>
                <span class="text-xs text-muted">{{ g.holder.kind === 'app' ? 'app' : 'job' }}</span>
              </NuxtLink>
              <span v-else class="inline-flex items-center gap-2 rounded-md border border-dashed border-default px-2.5 py-1 text-sm text-muted">
                <span class="size-3 rounded-sm border border-default" />{{ m.online && m.eligible ? 'Free for jobs' : 'Not available' }}
              </span>
            </li>
          </ul>
          <p v-else class="text-sm text-dimmed">No GPUs</p>
        </div>
      </article>
    </section>

    <div v-if="machines && !machines.length && jobs?.enabled" class="rounded-lg border border-dashed border-default p-10 text-center text-muted">
      Nomad reports no machines yet. Start a Nomad client and it shows up here.
    </div>
  </div>
</template>
