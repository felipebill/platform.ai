<script setup lang="ts">
/** The width of each line, for what comes in its place. */
defineProps<{ widths: string[] }>()
</script>

<template>
  <div class="lines" aria-hidden="true"><span v-for="(width, n) in widths" :key="n" class="skeleton" :style="{ width }"></span></div>
</template>
