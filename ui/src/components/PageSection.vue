<script setup lang="ts">
import { computed } from 'vue'
import { choices, choose } from '../sections'

const props = defineProps<{
  /** Keeps the choice of the person, so it does not change with the title. */
  name: string
  title: string
  note?: string
  isClosed?: boolean
}>()

const isOpen = computed(() => choices[props.name] ?? !props.isClosed)
function save(event: Event) {
  const now = (event.target as HTMLDetailsElement).open
  if (now !== isOpen.value) choose(props.name, now)
}
</script>

<template>
  <details class="section" :data-section="name" :open="isOpen" @toggle.self="save">
    <summary>
      <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6 3l5 5-5 5" /></svg>
      <h2>{{ title }}</h2>
      <span v-if="note" class="muted">{{ note }}</span>
    </summary>
    <div class="body"><slot /></div>
  </details>
</template>
