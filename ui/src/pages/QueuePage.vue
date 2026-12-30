<script setup lang="ts">
import { computed, nextTick, ref, useTemplateRef } from 'vue'
import { RouterLink } from 'vue-router'
import { BUSY_MS, CALM_MS, type Queue, type QueuedTask, usePolling } from '../api'
import ProblemNote from '../components/ProblemNote.vue'
import QueueRow from '../components/QueueRow.vue'

const AT_WORK = ['running', 'trying again', 'stopped']
const { answer, problem, updatedAt, ask } = usePolling<Queue>('/api/queue', ({ tasks }) =>
  tasks.some(({ state }) => state !== 'failed') ? BUSY_MS : CALM_MS,
)
const now = computed(() => updatedAt.value ?? new Date())
const countOf = (...states: string[]) =>
  Object.entries(answer.value?.counts ?? {}).reduce((sum, [state, amount]) => sum + (states.includes(state) ? amount : 0), 0)
const only = (...states: string[]): QueuedTask[] => (answer.value?.tasks ?? []).filter(({ state }) => states.includes(state))
const parts = computed(() => [
  { id: 'working', title: 'With a worker', count: countOf(...AT_WORK), tasks: only(...AT_WORK), none: 'No worker has a task now.' },
  // The first one to be taken comes first.
  { id: 'waiting', title: 'Waiting', count: countOf('waiting'), tasks: only('waiting').reverse(), none: 'Nothing waits for a worker.' },
  { id: 'failed', title: 'Failed', count: countOf('failed'), tasks: only('failed'), none: 'No task failed.' },
])

const said = ref('')
const note = useTemplateRef<HTMLElement>('note')
/** The row moves to another part, and the keyboard must not start again from the top. */
async function show(message: string) {
  said.value = message
  await ask()
  await nextTick()
  if (document.activeElement === document.body) note.value?.focus()
}
</script>

<template>
  <h1>Queue</h1>
  <p class="muted">The tasks of the workers. The runs that a person starts in a terminal are only in <RouterLink to="/">Runs</RouterLink>.</p>
  <ProblemNote v-if="problem" what="The queue" :problem="problem" :updated-at="updatedAt" @retry="ask" />
  <p v-if="!answer && !problem" class="muted">Loading the queue…</p>
  <template v-if="answer">
    <p v-if="!answer.knows_workers" class="panel" role="status"><strong>Nobody knows if the workers are alive</strong>, because Redis does not answer. A task whose worker stopped still looks as if it runs.</p>
    <p ref="note" role="status" tabindex="-1" :class="{ sr: !said }">{{ said }}</p>
    <section v-for="part in parts" :key="part.id" class="part" :aria-labelledby="part.id">
      <h2 :id="part.id">{{ part.title }} <span class="muted">{{ part.count }}</span></h2>
      <ul v-if="part.tasks.length" class="runs tasks">
        <QueueRow v-for="task in part.tasks" :key="task.id" :task="task" :now="now" @sent="show" />
      </ul>
      <p v-else class="muted">{{ part.none }}</p>
      <p v-if="part.count > part.tasks.length && part.tasks.length" class="muted">Only {{ part.tasks.length }} of {{ part.count }} are here.</p>
    </section>
    <p class="muted">Also {{ countOf('waiting for a person') }} waiting for a person, {{ countOf('finished') }} finished and {{ countOf('cancelled') }} cancelled.</p>
  </template>
</template>
