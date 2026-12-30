<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { continueRun, type QueuedTask } from '../api'
import { ago, issueUrl, runPath, when } from '../runs'
import StateTag from './StateTag.vue'

const props = defineProps<{ task: QueuedTask; now: Date }>()
const emit = defineEmits<{ sent: [message: string] }>()

const problem = ref('')
const isSending = ref(false)
const name = computed(() => props.task.title || props.task.run_id || props.task.id)
const time = computed(() => {
  const { state, since } = props.task
  if (state === 'failed') return when(since, props.now)
  const words = { waiting: 'waits for', running: 'working for', stopped: 'started', 'trying again': 'failed' }[state as string]
  return `${words} ${ago(since, props.now)}${state === 'stopped' || state === 'trying again' ? ' ago' : ''}`
})

async function send() {
  if (isSending.value) return
  problem.value = ''
  isSending.value = true
  try {
    const { is_new } = await continueRun(props.task.run_id!, props.task.stop!)
    emit('sent', is_new ? `"${name.value}" is in the queue again.` : `"${name.value}" had already continued, so nothing else was sent.`)
  } catch (error) {
    problem.value = `It did not go to the queue: ${(error as Error).message}`
  }
  isSending.value = false
}
</script>

<template>
  <li :data-state="task.state">
    <div class="what">
      <StateTag :state="task.state" />
      <RouterLink v-if="task.run_id" :to="runPath({ id: task.run_id })">{{ name }}</RouterLink>
      <strong v-else>{{ name }}</strong>
      <small>
        <template v-if="task.issue"><a :href="issueUrl(task)" target="_blank" rel="noopener"><span class="sr">Issue </span>#{{ task.issue }}<span class="sr"> on GitHub, in a new tab</span></a>, </template>{{ task.agent }}<template v-if="task.run_id">, <code>{{ task.run_id }}</code></template><template v-if="task.step && task.state !== 'waiting'">, step {{ task.step }}</template><template v-if="task.attempts">, {{ task.state === 'waiting' ? `${task.attempts} ${task.attempts === 1 ? 'attempt' : 'attempts'} before` : `attempt ${task.attempts}` }}</template>, {{ time }}
      </small>
      <p v-if="task.reason" class="reason">{{ task.reason }}</p>
      <p v-if="task.state === 'stopped'" class="error">Its worker probably stopped, because nobody has the lock of this issue. Another worker continues it by itself, if one is running.</p>
      <p v-if="task.state === 'trying again'">The same worker starts the next attempt by itself.</p>
      <p v-if="task.state === 'waiting' && !task.is_published">It is not in Kafka yet, so no worker can take it. The source puts it there.</p>
      <p v-if="problem" class="error" role="alert">{{ problem }}. <RouterLink :to="runPath({ id: task.run_id! })">See the run</RouterLink></p>
    </div>
    <p v-if="['running', 'stopped', 'trying again'].includes(task.state)" class="worker"><small>Worker</small> <code>{{ task.worker ?? 'unknown' }}</code></p>
    <button v-if="task.stop && task.run_id" type="button" class="btn" :aria-disabled="isSending" @click="send">Run again<span class="sr">: {{ name }}</span></button>
  </li>
</template>
