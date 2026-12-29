<script setup lang="ts">
import { computed, ref } from 'vue'
import { continueRun, type Run, type Stop } from '../api'
import { count, duration, money } from '../runs'

const props = defineProps<{ run: Run; stop: Stop }>()
const emit = defineEmits<{ continued: [isNew: boolean] }>()

const problem = ref('')
const isSending = ref(false)

const left = computed(() => {
  const { max_cost, max_calls, max_seconds } = props.stop
  const { cost, calls, seconds } = props.run
  const time = Math.max(0, max_seconds - seconds)
  return [
    ['Money', money(Math.max(0, max_cost - cost)), money(max_cost)],
    ['Calls to the model', count(Math.max(0, max_calls - calls)), count(max_calls)],
    ['Time working', time ? duration({ seconds: time, calls: 0 }) : 'None', duration({ seconds: max_seconds, calls: 0 })],
  ] as const
})

async function send() {
  if (isSending.value) return
  problem.value = ''
  isSending.value = true
  try {
    const { is_new } = await continueRun(props.run.id, props.stop.code)
    emit('continued', is_new)
  } catch (error) {
    problem.value = `The run did not continue: ${(error as Error).message}.`
  }
  isSending.value = false
}
</script>

<template>
  <section class="panel stop" aria-labelledby="stop">
    <h2 id="stop">{{ stop.problem ? 'This run cannot continue here' : 'This run can continue' }}</h2>
    <template v-if="stop.problem">
      <p>{{ stop.problem }}</p>
      <p v-if="stop.command">Then use <code>{{ stop.command }}</code></p>
    </template>
    <p v-else>
      <template v-if="stop.step">It goes on from the step <strong>{{ stop.step }}</strong>. The steps that ended do not run, or cost, again.</template>
      <template v-else>It stopped before the first step ended, so it starts from there.</template>
    </p>
    <div>
      <h3>What is left of the limits of this run</h3>
      <dl class="facts">
        <div v-for="[name, rest, all] in left" :key="name"><dt>{{ name }}</dt><dd>{{ rest }} <span class="muted">of {{ all }}</span></dd></div>
      </dl>
    </div>
    <p v-if="problem" class="error" role="alert">{{ problem }}</p>
    <p v-if="!stop.problem"><button class="btn primary" :aria-disabled="isSending" @click="send">Continue the run</button></p>
  </section>
</template>
