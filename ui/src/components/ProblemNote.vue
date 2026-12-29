<script setup lang="ts">
defineProps<{ what: string; problem: string; updatedAt: Readonly<Date> | null }>()
defineEmits<{ retry: [] }>()
</script>

<template>
  <p class="problem" role="alert">
    <span v-if="updatedAt"><strong>This is from {{ updatedAt.toLocaleTimeString('en-GB') }}.</strong> The server has a problem: {{ problem }}. Trying again.</span>
    <span v-else><strong>{{ what }} did not load.</strong> The server says: {{ problem }}. Is <code>platform-agent ui</code> still open?</span>
    <button class="btn" @click="$emit('retry')">Try now</button>
  </p>
</template>
