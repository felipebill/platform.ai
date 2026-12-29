<script setup lang="ts">
import { mark } from '../conversation'

defineProps<{ text: string; search: string }>()
</script>

<template>
  <template v-for="(part, n) in mark(text, search)" :key="n"><mark v-if="n % 2">{{ part }}</mark><template v-else>{{ part }}</template></template>
</template>
