<script setup lang="ts">
export interface BarRow { key: string, label: string, note?: string, size: number, value: string, hint: string }
const props = defineProps<{ title: string, rows: BarRow[], empty: string, fault?: boolean }>()
const largest = computed(() => Math.max(0, ...props.rows.map(r => r.size)) || 1)
</script>

<template>
  <section class="rounded-lg border border-default bg-[var(--ah-panel)] p-4" :aria-label="title">
    <h2 class="silk text-sm text-muted mb-3">{{ title }}</h2>
    <ul v-if="rows.length" class="space-y-3">
      <li v-for="r in rows" :key="r.key">
        <div class="flex items-baseline gap-2 text-sm">
          <span class="font-medium truncate">{{ r.label }}</span>
          <span v-if="r.note" class="text-xs text-muted truncate">{{ r.note }}</span>
          <span class="data ml-auto shrink-0">{{ r.value }}</span>
        </div>
        <UTooltip :text="r.hint">
          <div class="h-1.5 mt-1.5 rounded bg-[var(--ah-rule)]/60 overflow-hidden">
            <div class="h-full rounded" :class="fault ? 'bg-[var(--ah-fault)]' : 'bg-primary'" :style="{ width: `${(r.size / largest) * 100}%` }" />
          </div>
        </UTooltip>
      </li>
    </ul>
    <p v-else class="text-sm text-dimmed">{{ empty }}</p>
  </section>
</template>
