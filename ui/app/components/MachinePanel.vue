<script setup lang="ts">
const props = defineProps<{
  machine: LiveMachine, history: LiveHistory, runs: LiveRun[], span: number, edge: () => number, kiosk: boolean
}>()

const m = computed(() => props.machine)
const open = computed(() => m.value.state !== 'offline' && m.value.mem_total != null)
const series = computed(() => props.history.machines[m.value.key] ?? {})
const line = (key: string, name: string, color: string, below = false): ChartLine =>
  ({ name, values: series.value[key] ?? [], color, below })

const cpu = computed(() => m.value.cores.length ? m.value.cores.reduce((a, b) => a + b, 0) / m.value.cores.length : null)
const cpuLines = computed(() => [line('cpu', 'busy', '--ah-cpu')])
const used = computed(() => m.value.mem_total == null || m.value.mem_available == null ? null : m.value.mem_total - m.value.mem_available)
const memLines = computed(() => [line('mem', 'used', '--ah-mem')])
const memShare = computed(() => (used.value ?? 0) / (m.value.mem_total || 1))
const cachedShare = computed(() => Math.min(m.value.mem_cached ?? 0, m.value.mem_available ?? 0) / (m.value.mem_total || 1))

const hasNet = computed(() => m.value.net_down != null)
const netLines = computed(() => [line('up', 'up', '--ah-net-up'), line('down', 'down', '--ah-net-down', true)])
const netMax = computed(() => {
  const all = [...(series.value.up ?? []), ...(series.value.down ?? [])]
  return niceCeiling(all.reduce<number>((top, v) => Math.max(top, v ?? 0), 100 * 1024))
})

const DISKS = 4
const disks = computed(() => {
  const share = (d: LiveMachine['disks'][number]) => d.used / d.total
  const [root, rest] = [m.value.disks.filter(d => d.mount === '/'), m.value.disks.filter(d => d.mount !== '/')]
  return [...root, ...rest.sort((a, b) => share(b) - share(a))]
})

const diskFree = computed(() => m.value.disks.reduce((sum, d) => sum + d.total - d.used, 0))

const rows = computed(() => {
  const stats = hasNet.value ? 4 : 3
  const cards = m.value.gpus.length
  if (stats + cards <= 4) return [stats + cards]
  const gpuRows = Math.ceil(cards / 4)
  return [stats, ...Array.from({ length: gpuRows }, (_, i) => Math.ceil((cards - i) / gpuRows))]
})
const spans = computed(() => rows.value.flatMap(n => Array(n).fill(12 / n)))
const wide = (i: number) => {
  const last = i === spans.value.length - 1 && spans.value.length % 2 === 1
  return { '--wide': spans.value[i], '--medium': last ? 12 : 6 }
}

const running = computed(() => props.runs.filter(r => r.state === 'running' && r.machine === m.value.name).length)
const STATE = { online: 'Online', offline: 'Offline', stale: 'Not answering' }
const LED = { online: 'running', offline: 'failed', stale: 'unhealthy' }
const facts = computed(() => [
  m.value.uptime == null ? '' : `up ${ago(m.value.uptime)}`,
  running.value ? `${running.value} ${running.value === 1 ? 'job' : 'jobs'} running` : '',
  props.kiosk ? '' : m.value.address ?? '',
].filter(Boolean))
</script>

<template>
  <section
    class="machine-panel" :class="{ 'machine-panel-fill': kiosk && open }"
    :style="{ '--rows': rows.length }" :aria-label="`${m.name}: ${STATE[m.state]}`"
  >
    <header class="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5">
      <span class="led" :data-state="LED[m.state]" />
      <h2 class="text-lg font-semibold text-highlighted leading-tight">{{ m.name }}</h2>
      <span class="text-sm" :class="m.state === 'offline' ? 'text-[var(--ah-hot)]' : m.state === 'stale' ? 'text-[var(--ah-warm)]' : 'text-muted'">{{ STATE[m.state] }}</span>
      <span v-if="m.note" class="text-sm text-muted">{{ m.note }}</span>
      <span v-if="!open && m.gpus.length" class="ml-auto text-sm text-muted">{{ m.gpus.map(g => g.name).join(', ') }}</span>
      <div v-if="open" class="flex flex-wrap gap-x-5 text-sm text-muted tabular-nums sm:ml-auto">
        <span v-for="f in facts" :key="f">{{ f }}</span>
        <UTooltip v-if="m.ahost" text="AHost and its apps run on this machine"><span class="text-primary font-medium">AHost</span></UTooltip>
      </div>
    </header>

    <div v-if="open" class="metric-grid" :class="{ 'opacity-60': m.state === 'stale' }">
      <MetricCell title="CPU" color="--ah-cpu" :detail="m.cores.length ? `${m.cores.length} threads` : ''" :style="wide(0)">
        <template #value>
          <span class="readout" :class="heatClass(cpu, 75, 90)">{{ percent(cpu) }}</span>
          <span v-if="m.load" class="text-xs text-muted tabular-nums">load {{ m.load.map(l => l.toFixed(1)).join(', ') }}</span>
        </template>
        <DotChart class="flex-1 min-h-14 sm:min-h-20" :at="history.at" :lines="cpuLines" :span="span" :max="100" :edge="edge" :format="percent" :label="`CPU use, now ${percent(cpu)}`" />
        <div class="flex items-end gap-px h-6" role="img" :aria-label="`Use per thread: ${m.cores.map(c => Math.round(c)).join(', ')} percent`">
          <div v-for="(c, i) in m.cores" :key="i" class="thread" :title="`Thread ${i}: ${percent(c)}`">
            <div :style="{ height: `${Math.min(100, Math.max(4, c))}%` }" />
          </div>
        </div>
      </MetricCell>

      <MetricCell title="Memory" color="--ah-mem" :detail="m.mem_total ? `${bytes(m.mem_total)} total` : ''" :style="wide(1)">
        <template #value>
          <span class="readout" :class="heatClass(memShare * 100, 75, 90)">{{ bytes(used) }}</span>
          <span class="text-xs text-muted tabular-nums">{{ percent(memShare * 100) }} used</span>
        </template>
        <DotChart class="flex-1 min-h-14 sm:min-h-20" :at="history.at" :lines="memLines" :span="span" :max="m.mem_total || 1" :edge="edge" :format="bytes" :label="`Memory in use, now ${bytes(used)} of ${bytes(m.mem_total)}`" />
        <div class="space-y-1.5">
          <MeterBar :share="memShare" :extra="cachedShare" color="--ah-mem" />
          <div class="flex justify-between gap-3 text-xs text-muted tabular-nums">
            <span>{{ bytes(m.mem_cached) }} cached</span>
            <span v-if="m.swap_total">swap {{ bytes(m.swap_used) }} of {{ bytes(m.swap_total) }}</span>
          </div>
        </div>
      </MetricCell>

      <MetricCell v-if="hasNet" title="Network" color="--ah-net" :style="wide(2)">
        <template #aside>scale {{ rate(netMax) }}</template>
        <template #value>
          <span class="readout-pair"><UIcon name="i-lucide-arrow-up" class="text-[var(--ah-net-up)]" />{{ rate(m.net_up) }}<small>up</small></span>
          <span class="readout-pair"><UIcon name="i-lucide-arrow-down" class="text-[var(--ah-net-down)]" />{{ rate(m.net_down) }}<small>down</small></span>
        </template>
        <DotChart class="flex-1 min-h-28" :at="history.at" :lines="netLines" :span="span" :max="netMax" :edge="edge" :format="rate" :label="`Network, now ${rate(m.net_up)} up and ${rate(m.net_down)} down`" />
      </MetricCell>

      <MetricCell title="Disk" color="--ah-disk" :style="wide(hasNet ? 3 : 2)">
        <template v-if="m.disk_read != null" #aside>{{ bytes(diskFree) }} free</template>
        <template v-if="m.disk_read != null" #value>
          <span class="readout-pair">{{ rate(m.disk_read) }}<small>read</small></span>
          <span class="readout-pair">{{ rate(m.disk_write) }}<small>write</small></span>
        </template>
        <template v-else-if="m.disks.length" #value>
          <span class="readout-pair">{{ bytes(diskFree) }}<small>free on {{ m.disks.length }} {{ m.disks.length === 1 ? 'disk' : 'disks' }}</small></span>
        </template>
        <ul class="flex-1 flex flex-col gap-2.5" :class="hasNet ? 'justify-between' : 'pt-2'">
          <li v-for="d in disks.slice(0, DISKS)" :key="d.mount" class="space-y-1">
            <div class="flex justify-between gap-3 text-xs">
              <span class="truncate text-highlighted">{{ d.mount }}</span>
              <span class="shrink-0 text-muted tabular-nums">{{ bytes(d.used) }} of {{ bytes(d.total) }} <span class="inline-block w-8 text-right text-highlighted" :class="heatClass(100 * d.used / d.total, 75, 90)">{{ percent(100 * d.used / d.total) }}</span></span>
            </div>
            <MeterBar :share="d.used / d.total" color="--ah-disk" />
          </li>
          <li v-if="disks.length > DISKS" class="text-xs text-muted" :title="disks.slice(DISKS).map(d => d.mount).join(', ')">{{ disks.length - DISKS }} more, all emptier</li>
        </ul>
      </MetricCell>

      <GpuCell
        v-for="(g, i) in m.gpus" :key="g.label" :gpu="g" :machine="m" :series="series" :runs="runs"
        :at="history.at" :span="span" :edge="edge" :style="wide((hasNet ? 4 : 3) + i)"
      />
    </div>
  </section>
</template>
