<script setup lang="ts">
import { computed, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { type Graph, type RunDetails, usePolling } from '../api'
import ProblemNote from '../components/ProblemNote.vue'
import RunGraph from '../components/RunGraph.vue'
import StateTag from '../components/StateTag.vue'
import { draw } from '../graph'
import { duration, issueUrl, money, pauseFor, pullRequestUrl, STATES, when } from '../runs'

const props = defineProps<{ id: string }>()
const details = usePolling<RunDetails>(`/api/runs/${encodeURIComponent(props.id)}`, ({ run }) => pauseFor([run]))
// It only changes with the program, so one answer is enough.
const graph = usePolling<Graph>('/api/graph', () => null)

const run = computed(() => details.answer.value?.run)
const problem = computed(() => details.problem.value || graph.problem.value)
const updatedAt = details.updatedAt
const now = computed(() => updatedAt.value ?? new Date())
const isOver = computed(() => ['finished', 'cancelled'].includes(run.value?.state ?? ''))
const drawing = computed(() =>
  graph.answer.value && details.answer.value ? draw(graph.answer.value, details.answer.value) : null,
)
const news = computed(() => {
  const current = drawing.value?.boxes.find((box) => box.isCurrent)
  return run.value ? `${STATES[run.value.state]}${current ? `, step ${current.name}` : ''}` : ''
})

function retry() {
  void details.ask()
  void graph.ask()
}
watch(run, (found) => {
  if (found?.title) document.title = `${found.title}, platform.ai`
})
</script>

<template>
  <RouterLink class="back" to="/">All runs</RouterLink>
  <ProblemNote v-if="problem" what="The run" :problem="problem" :updated-at="updatedAt" @retry="retry" />
  <h1 v-if="!run">Run {{ id }}</h1>
  <p v-if="!run && !problem" class="muted">Loading the run…</p>
  <template v-if="run">
    <header class="title">
      <StateTag :state="run.state" />
      <h1>{{ run.title || run.id }}</h1>
      <p class="muted">
        <template v-if="run.issue"><a :href="issueUrl(run)" target="_blank" rel="noopener">Issue #{{ run.issue }}<span class="sr">, in a new tab</span></a>, </template>
        <template v-if="run.pull_request"><a :href="pullRequestUrl(run)" target="_blank" rel="noopener">pull request #{{ run.pull_request }}<span class="sr">, in a new tab</span></a>, </template>
        {{ run.agent }}, <code>{{ run.id }}</code><template v-if="run.dry_run">, dry run</template>
      </p>
      <p v-if="run.reason" class="reason">{{ run.reason }}</p>
    </header>
    <p class="sr" aria-live="polite">{{ news }}</p>
    <dl class="facts">
      <div><dt>Started</dt><dd>{{ when(run.started_at, now) }}</dd></div>
      <div><dt>Time working</dt><dd>{{ duration(run) }}</dd></div>
      <div><dt>Cost</dt><dd>{{ money(run.cost) }}</dd></div>
      <div><dt>Calls to the model</dt><dd>{{ run.calls }}</dd></div>
    </dl>
    <section v-if="drawing" class="panel" aria-labelledby="steps">
      <h2 id="steps">Steps</h2>
      <p v-if="!details.answer.value?.steps.length && isOver" class="muted">This run is from before the steps were recorded.</p>
      <p v-if="drawing.missing.length" class="muted">The graph changed after this run, which also had: {{ drawing.missing.join(', ') }}.</p>
      <RunGraph :drawing="drawing" :is-over="isOver" />
    </section>
  </template>
</template>
