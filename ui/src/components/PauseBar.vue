<script setup lang="ts">
import { computed, ref } from 'vue'
import { CALM_MS, setPause, usePolling, type PauseState } from '../api'
import { when } from '../runs'

const { answer, updatedAt, ask } = usePolling<PauseState>('/api/pause', () => CALM_MS)
const pause = computed(() => answer.value?.pause ?? null)
const problem = ref('')
const isSending = ref(false)

async function send() {
  if (isSending.value) return
  const isPaused = !pause.value
  problem.value = ''
  isSending.value = true
  try {
    answer.value = await setPause(isPaused)
  } catch (error) {
    problem.value = `The agents were not ${isPaused ? 'paused' : 'unpaused'}: ${(error as Error).message}.`
  }
  isSending.value = false
  // An answer from before the click can still be on its way.
  void ask()
}
</script>

<template>
  <!-- One button for both, so that the focus stays on it. -->
  <section class="pause" :class="{ on: pause }" aria-label="Pause">
    <div role="status">
      <p v-if="pause">
        <strong>All the agents are paused.</strong>
        {{ when(pause.at, updatedAt ?? new Date()) }}, by {{ pause.by }}. After the pause, the runs go on from where they stopped.
      </p>
    </div>
    <p v-if="problem" class="failure" role="alert">{{ problem }}</p>
    <button v-if="answer" class="btn" :aria-disabled="isSending" @click="send">{{ pause ? 'Unpause' : 'Pause all the agents' }}</button>
  </section>
</template>
