<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ path: string; diff: string }>()

const lines = computed(() =>
  props.diff
    .split('\n')
    // The path is already in the title.
    .slice(2)
    .map((text) => ({ text, kind: { '+': 'add', '-': 'delete', '@': 'place' }[text.charAt(0)] })),
)
const count = (kind: string) => lines.value.filter((line) => line.kind === kind).length
const note = computed(() => {
  if (props.diff.startsWith('--- /dev/null')) return 'new file'
  return props.diff.split('\n', 2)[1] === '+++ /dev/null' ? 'deleted' : ''
})
</script>

<template>
  <figure class="diff">
    <figcaption><code>{{ path }}</code> <span>{{ note ? `${note}, ` : '' }}+{{ count('add') }} −{{ count('delete') }}</span></figcaption>
    <!-- A keyboard can only scroll what it can focus. -->
    <pre tabindex="0" :aria-label="`Changes of ${path}`"><code><span v-for="(line, n) in lines" :key="n" :class="line.kind">{{ line.text || ' ' }}</span></code></pre>
  </figure>
</template>
