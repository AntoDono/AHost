<script setup lang="ts">
const { view, history, error, edge } = useLive()
const { kiosk, enter, leave } = useKiosk()

const rank = { online: 0, stale: 1, offline: 2 }
const machines = computed(() => [...(view.value?.machines ?? [])]
  .sort((a, b) => Number(b.ahost) - Number(a.ahost) || rank[a.state] - rank[b.state] || a.name.localeCompare(b.name)))
const online = computed(() => machines.value.filter(m => m.state === 'online').length)
const gpus = computed(() => machines.value.filter(m => m.state === 'online').flatMap(m => m.gpus.map(g => ({ ...g, open: m.takes_jobs }))))
const free = computed(() => gpus.value.filter(g => g.healthy && !g.holder && !g.in_use && (g.open || view.value?.jobs === 'off')).length)
const summary = computed(() => {
  const parts = [`${online.value} of ${machines.value.length} online`]
  if (gpus.value.length) parts.push(`${free.value} of ${gpus.value.length} GPUs free`)
  return parts.join(', ')
})
const clock = computed(() => view.value ? new Date(view.value.now * 1000).toLocaleTimeString([], { hour12: false }) : '')
</script>

<template>
  <div :class="kiosk ? 'kiosk' : 'max-w-[110rem] mx-auto space-y-4'">
    <header class="flex flex-wrap items-end gap-x-4 gap-y-2">
      <div class="flex flex-wrap items-baseline gap-x-4">
        <h1 class="silk text-3xl text-highlighted">Machines</h1>
        <p v-if="view" class="text-sm text-muted tabular-nums">{{ summary }}. Charts show the last {{ view.window / 60 }} minutes.</p>
      </div>
      <div class="ml-auto flex items-center gap-3">
        <span v-if="view" class="inline-flex items-center gap-2 text-sm tabular-nums" :class="error ? 'text-[var(--ah-hot)]' : 'text-muted'">
          <span class="led !size-2" :data-state="error ? 'failed' : 'running'" />{{ error ? `Paused at ${clock}` : clock }}
        </span>
        <UButton v-if="!kiosk" color="neutral" variant="soft" icon="i-lucide-maximize" label="Full screen" @click="enter" />
        <UButton v-else color="neutral" variant="ghost" icon="i-lucide-minimize" aria-label="Leave full screen" @click="leave" />
      </div>
    </header>

    <UAlert v-if="error" color="error" variant="soft" icon="i-lucide-triangle-alert" title="Can't read the machines, trying again every second" :description="error" />
    <UAlert v-if="view?.warnings.length" color="warning" variant="soft" icon="i-lucide-triangle-alert" :title="view.warnings.join('. ')" />

    <template v-if="!machines.length && !error">
      <div v-for="i in 2" :key="i" class="h-72 rounded-lg border border-default bg-[var(--ah-panel)] animate-pulse" />
    </template>
    <div v-if="view && machines.length" class="machines-layout">
      <div class="machines-stack">
        <MachinePanel
          v-for="m in machines" :key="m.key" :machine="m" :history="history" :runs="view.runs"
          :span="view.window" :edge="edge" :kiosk="kiosk"
        />
      </div>
      <QueuePanel :view="view" :kiosk="kiosk" />
    </div>
  </div>
</template>
