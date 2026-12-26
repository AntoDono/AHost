<script setup lang="ts">
const props = defineProps<{
  gpu: LiveGpu, machine: LiveMachine, series: Record<string, (number | null)[]>, runs: LiveRun[]
  at: number[], span: number, edge: () => number
}>()

const lines = computed<ChartLine[]>(() => [
  { name: 'use', values: props.series[`gpu${props.gpu.label}.util`] ?? [], color: '--ah-gpu' },
])
const gb = (n: number | null) => n == null ? '–' : (n / 1024).toFixed(1)
const holder = computed(() => {
  const h = props.gpu.holder
  if (!h) return null
  if (h.kind === 'app') return { name: h.name, kind: 'app', to: { path: '/rack', query: { app: h.name } } }
  return { name: props.runs.find(r => r.id === h.name)?.job ?? h.name, kind: 'job', to: { path: '/queue', query: { run: h.name } } }
})
const free = computed(() => props.machine.takes_jobs && props.machine.state === 'online' ? 'Free for jobs' : 'Not in use')
</script>

<template>
  <MetricCell :title="`GPU ${gpu.label}`" color="--ah-gpu" :detail="gpu.name">
    <template #aside>
      <span :class="heatClass(gpu.temp, 70, 85)">{{ gpu.temp == null ? '–' : `${Math.round(gpu.temp)} °C` }}</span>
    </template>
    <template #value>
      <span class="readout">{{ percent(gpu.util) }}</span>
      <span class="text-xs text-muted tabular-nums">
        {{ gpu.power == null ? '–' : Math.round(gpu.power) }}<template v-if="gpu.power_limit"> of {{ Math.round(gpu.power_limit) }}</template> W
      </span>
    </template>
    <DotChart class="flex-1 min-h-14 sm:min-h-20" :at="at" :lines="lines" :span="span" :max="100" :edge="edge" :format="percent" :label="`GPU ${gpu.label} use, now ${percent(gpu.util)}`" />
    <div class="space-y-1.5">
      <MeterBar :share="(gpu.used_mib ?? 0) / (gpu.total_mib || 1)" color="--ah-gpu" />
      <div class="flex items-baseline justify-between gap-3 text-xs">
        <span class="text-muted tabular-nums whitespace-nowrap">{{ gb(gpu.used_mib) }} of {{ gb(gpu.total_mib) }} GB</span>
        <span v-if="!gpu.healthy" class="inline-flex items-center gap-1 text-[var(--ah-hot)]"><UIcon name="i-lucide-triangle-alert" class="size-3.5" />Unhealthy</span>
        <NuxtLink v-else-if="holder" :to="holder.to" class="min-w-0 truncate text-highlighted font-medium hover:underline focus-visible:outline-2 focus-visible:outline-primary" :title="`Held by the ${holder.kind} ${gpu.holder?.name}`">
          {{ holder.name }} <span class="text-muted font-normal">{{ holder.kind }}</span>
        </NuxtLink>
        <span v-else class="text-muted">{{ free }}</span>
      </div>
    </div>
  </MetricCell>
</template>
