<script setup lang="ts">
const props = defineProps<{
  at: number[]
  lines: ChartLine[]
  span: number
  max: number
  edge: () => number
  format: (n: number | null | undefined) => string
  label: string
}>()

const PITCH_REM = 0.3125
const root = useTemplateRef('root')
const canvas = useTemplateRef('canvas')
const colorMode = useColorMode()
const hoverX = ref<number | null>(null)
const tip = shallowRef<{ x: number, left: boolean, time: string, rows: { name: string, color: string, text: string }[] } | null>(null)

let means: Map<number, number>[] = []
let meansStep = 0
let drawn = ''
let version = 0
let size = { w: 0, h: 0, dpr: 1, rem: 16 }

function measure() {
  if (!root.value || !canvas.value) return
  const dpr = window.devicePixelRatio || 1
  const { width, height } = root.value.getBoundingClientRect()
  size = { w: width, h: height, dpr, rem: parseFloat(getComputedStyle(document.documentElement).fontSize) }
  canvas.value.width = Math.round(width * dpr)
  canvas.value.height = Math.round(height * dpr)
  meansStep = 0
  drawn = ''
  draw()
}

function paint(name: string) {
  return getComputedStyle(root.value!).getPropertyValue(name).trim()
}

function draw() {
  const ctx = canvas.value?.getContext('2d')
  const W = canvas.value?.width ?? 0
  const H = canvas.value?.height ?? 0
  if (!ctx || !W || !H) return
  const pitch = Math.max(4, Math.round(PITCH_REM * size.rem * size.dpr))
  const dot = Math.max(1, Math.round(pitch * 0.36))
  const step = props.span / Math.floor(W / pitch)
  const edge = props.edge()
  const newest = Math.floor(edge / step)
  const shift = Math.round((edge / step - newest) * pitch)
  const state = [version, W, H, newest, shift, hoverX.value, colorMode.value].join()
  if (state === drawn) return
  drawn = state
  if (step !== meansStep) {
    means = props.lines.map(l => bucketMeans(props.at, l.values, step))
    meansStep = step
  }

  ctx.clearRect(0, 0, W, H)
  const mirrored = props.lines.some(l => l.below)
  const base = mirrored ? Math.round(H / 2) : H - Math.ceil(size.dpr)
  const room = mirrored ? base - size.dpr * 2 : base - size.dpr * 2
  const rows = Math.floor(room / pitch)
  const xOf = (bucket: number) => W - shift + (newest - bucket) * -pitch + Math.round(pitch / 2)
  const columns = Math.ceil(W / pitch) + 1
  const faint = paint('--ah-dot')

  props.lines.forEach((line, n) => {
    const values = means[n]!
    const way = line.below ? 1 : -1
    const color = paint(line.color)
    const lift = (v: number) => Math.min(1, Math.max(0, v / props.max)) * room
    const unlit = new Path2D()
    const lit = new Path2D()
    for (let k = 0; k <= columns; k++) {
      const x = xOf(newest - k) - Math.floor(dot / 2)
      const v = values.get(newest - k)
      const top = v === undefined ? -1 : lift(v)
      for (let r = 0; r < rows; r++) {
        const up = (r + 0.5) * pitch
        const y = Math.round(base + way * up - dot / 2)
        ;(up <= top ? lit : unlit).rect(x, y, dot, dot)
      }
    }
    ctx.fillStyle = faint
    ctx.fill(unlit)
    ctx.fillStyle = color
    ctx.globalAlpha = 0.62
    ctx.fill(lit)
    ctx.globalAlpha = 1

    ctx.beginPath()
    let open = false
    for (let k = columns; k >= 0; k--) {
      const v = values.get(newest - k)
      if (v === undefined) {
        open = false
        continue
      }
      const y = base + way * Math.max(lift(v), size.dpr)
      if (open) ctx.lineTo(xOf(newest - k), y)
      else ctx.moveTo(xOf(newest - k), y)
      open = true
    }
    ctx.strokeStyle = color
    ctx.lineWidth = Math.max(1.5, size.rem / 10) * size.dpr
    ctx.lineJoin = 'round'
    ctx.stroke()
  })
  ctx.fillStyle = paint('--ah-rule')
  ctx.fillRect(0, base, W, Math.ceil(size.dpr))

  if (hoverX.value === null) {
    tip.value = null
    return
  }
  const bucket = Math.round(newest - (W - shift + pitch / 2 - hoverX.value * size.dpr) / pitch)
  const x = xOf(bucket)
  ctx.fillStyle = paint('--ah-muted')
  ctx.fillRect(x, 0, Math.ceil(size.dpr), H)
  tip.value = {
    x: x / size.dpr,
    left: x > W / 2,
    time: new Date(bucket * step * 1000).toLocaleTimeString([], { hour12: false }),
    rows: props.lines.map((l, i) => ({ name: l.name, color: l.color, text: props.format(means[i]!.get(bucket)) })),
  }
}

watch(() => [props.at, props.lines, props.max], () => {
  version++
  meansStep = 0
  draw()
})
watch(() => colorMode.value, () => nextTick(draw))

function hover(e: PointerEvent) {
  hoverX.value = e.clientX - root.value!.getBoundingClientRect().left
  draw()
}
function unhover() {
  hoverX.value = null
  draw()
}

onMounted(() => {
  const observer = new ResizeObserver(measure)
  observer.observe(root.value!)
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  const t = setInterval(draw, calm ? 1000 : 80)
  onBeforeUnmount(() => {
    observer.disconnect()
    clearInterval(t)
  })
})
</script>

<template>
  <div ref="root" class="relative min-h-0" role="img" :aria-label="label" @pointermove="hover" @pointerleave="unhover">
    <canvas ref="canvas" class="absolute inset-0 size-full" />
    <div
      v-if="tip" class="absolute top-0 z-10 pointer-events-none rounded-md border border-default bg-elevated px-2 py-1 text-xs whitespace-nowrap shadow-sm"
      :style="tip.left ? { right: `calc(100% - ${tip.x}px + 0.5rem)` } : { left: `calc(${tip.x}px + 0.5rem)` }"
    >
      <div class="text-muted tabular-nums">{{ tip.time }}</div>
      <div v-for="r in tip.rows" :key="r.name" class="flex items-center gap-1.5">
        <span class="w-2.5 h-0.5 rounded" :style="{ background: `var(${r.color})` }" />
        <span class="text-highlighted font-medium tabular-nums">{{ r.text }}</span>
        <span v-if="tip.rows.length > 1" class="text-muted">{{ r.name }}</span>
      </div>
    </div>
  </div>
</template>
