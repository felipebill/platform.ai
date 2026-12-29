<script setup lang="ts">
import type { RunState } from '../api'
import { STATES } from '../runs'

defineProps<{ state: RunState }>()

// Each state has its own shape too, for who does not see the colors.
const SHAPES: Record<RunState, string> = {
  'waiting for a person': 'M8 5a2 2 0 1 0 0-.01M3.5 14c.6-3 2.2-4.5 4.5-4.5s3.9 1.5 4.5 4.5',
  failed: 'M8 2.5v6.5M8 12.4v.6',
  stopped: 'M4 4h8v8H4z',
  'trying again': 'M13 8a5 5 0 1 1-1.5-3.5M12 1.5v3.3H8.7',
  running: 'M8 2a6 6 0 1 1-6 6',
  waiting: 'M3 8h10',
  finished: 'M3 8.5l3.5 3.5L13 4.5',
  cancelled: 'M4 4l8 8M12 4l-8 8',
}
</script>

<template>
  <span class="state" :data-state="state">
    <svg viewBox="0 0 16 16" aria-hidden="true"><path :d="SHAPES[state]" /></svg>{{ STATES[state] }}
  </span>
</template>
