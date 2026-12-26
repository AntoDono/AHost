<script setup lang="ts">
defineProps<{ title: string, color: string, detail?: string }>()
</script>

<template>
  <div class="metric-cell">
    <div class="flex items-baseline gap-2 min-w-0">
      <h3 class="silk text-sm shrink-0" :style="{ color: `var(${color})` }">{{ title }}</h3>
      <span v-if="detail" class="text-xs text-muted truncate">{{ detail }}</span>
      <span class="ml-auto shrink-0 text-xs text-muted tabular-nums"><slot name="aside" /></span>
    </div>
    <div class="flex items-baseline justify-between gap-3 min-w-0"><slot name="value" /></div>
    <slot />
  </div>
</template>
