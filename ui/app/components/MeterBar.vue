<script setup lang="ts">
defineProps<{ share: number, extra?: number, color: string }>()
const width = (n: number) => `${Math.min(100, Math.max(0, 100 * n))}%`
</script>

<template>
  <div class="flex h-1.5 rounded-full overflow-hidden bg-[var(--ah-track)]" aria-hidden="true">
    <div class="h-full rounded-full transition-[width] duration-500" :style="{ width: width(share), background: `var(${color})` }" />
    <div v-if="extra" class="h-full ml-px opacity-35 transition-[width] duration-500" :style="{ width: width(extra), background: `var(${color})` }" />
  </div>
</template>
