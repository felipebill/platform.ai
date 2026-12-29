<script setup lang="ts">
import { computed, nextTick, useTemplateRef, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { type Graph, type RunDetails, usePolling } from '../api'
import ProblemNote from '../components/ProblemNote.vue'
import RunGraph from '../components/RunGraph.vue'
import StepPanel from '../components/StepPanel.vue'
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

const route = useRoute()
const router = useRouter()
const steps = computed(() => details.answer.value?.steps ?? [])
/** From 1. Without a choice in the address, the page follows the last step. */
const selected = computed(() => {
  const chosen = Number(route.query.step)
  return Number.isInteger(chosen) && chosen >= 1 && chosen <= steps.value.length ? chosen : steps.value.length
})
const selectedName = computed(() => steps.value[selected.value - 1]?.step)
/** The numbers of all the times that the same step ran. */
const visits = computed(() => steps.value.flatMap(({ step }, n) => (step === selectedName.value ? [n + 1] : [])))
const kind = computed(() => graph.answer.value?.steps.find(({ name }) => name === selectedName.value)?.kind ?? '')

const panel = useTemplateRef<HTMLElement>('panel')
async function select(number: number, { isFromGraph = false } = {}) {
  await router.replace({ query: number === steps.value.length ? {} : { step: number } })
  await nextTick()
  // On a phone the details are below the graph, out of the screen.
  if (!isFromGraph || !matchMedia('(max-width: 999px)').matches) return
  panel.value?.focus({ preventScroll: true })
  panel.value?.scrollIntoView({ block: 'start' })
}
const selectName = (name: string) =>
  select(steps.value.findLastIndex(({ step }) => step === name) + 1, { isFromGraph: true })

function retry() {
  void details.ask()
  if (!graph.answer.value) void graph.ask()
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
    <div v-if="drawing" class="split">
      <section class="panel" aria-labelledby="steps">
        <h2 id="steps">Steps</h2>
        <p v-if="!details.answer.value?.steps.length && isOver" class="muted">This run is from before the steps were recorded.</p>
        <p v-if="drawing.missing.length" class="muted">The graph changed after this run, which also had: {{ drawing.missing.join(', ') }}.</p>
        <RunGraph :drawing="drawing" :is-over="isOver" :selected="selectedName" @select="selectName" />
      </section>
      <section v-if="steps.length" ref="panel" class="panel detail" tabindex="-1" aria-labelledby="step">
        <StepPanel
          :key="selected"
          :run-id="id"
          :number="selected"
          :step="steps[selected - 1]!"
          :kind="kind"
          :visits="visits"
          :is-over="isOver"
          @select="select"
        />
      </section>
    </div>
  </template>
</template>
