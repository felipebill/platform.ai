<script setup lang="ts">
import { computed, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { BUSY_MS, CALM_MS, type Step, type StepDetails, usePolling } from '../api'
import { kindName } from '../graph'
import { count, duration, money, when } from '../runs'
import DiffView from './DiffView.vue'
import ProblemNote from './ProblemNote.vue'

const props = defineProps<{
  runId: string
  /** From 1, among all the steps of the run. */
  number: number
  step: Step
  kind: string
  visits: number[]
  isOver: boolean
}>()
defineEmits<{ select: [number: number] }>()

const { answer, problem, updatedAt, ask } = usePolling<StepDetails>(
  `/api/runs/${encodeURIComponent(props.runId)}/steps/${props.number}`,
  // What a step changed is known only after the next one.
  () => (props.step.state === 'running' ? BUSY_MS : props.isOver ? null : CALM_MS),
)
watch([() => props.step.state, () => props.step.attempts, () => props.isOver], () => ask())

const usesModel = computed(() => props.kind === 'model' || props.step.calls > 0)
const facts = computed(() => {
  const { step } = props
  const found: [string, string][] = [
    ['Started', when(step.started_at, new Date())],
    ['Time working', duration({ seconds: step.seconds, calls: 0 }).replace('Not started', 'Still going')],
    ['Attempts', String(step.attempts)],
  ]
  if (!usesModel.value) return found
  found.push(['Cost', money(step.cost)], ['Calls to the model', String(step.calls)])
  if (step.agent) found.unshift(['Agent', step.agent])
  const known = (tokens: number | null) => (tokens === null ? 'Not recorded' : count(tokens))
  if (step.input_tokens === null) found.push(['Tokens', count(step.tokens)])
  else
    found.push(
      ['Tokens in', known(step.input_tokens)],
      ['From the cache', known(step.cached_tokens)],
      ['Tokens out', known(step.output_tokens)],
    )
  return found
})
const isEmpty = computed(() => {
  const found = answer.value
  return found && ![found.input, found.output, found.files, found.changes].some((list) => list.length)
})
const changesTitle = computed(() => {
  if (props.step.step !== 'publish') return 'What it changed'
  return props.step.state === 'done' ? 'What it published' : 'What it has to publish'
})
</script>

<template>
  <header>
    <h2 id="step">{{ step.step }}</h2>
    <span class="kind">{{ kindName(kind) || 'No longer in the graph' }}, {{ step.state }}</span>
  </header>
  <div v-if="visits.length > 1" class="chips" role="group" aria-label="Times that this step ran">
    <button v-for="(visit, n) in visits" :key="visit" :aria-pressed="visit === number" @click="$emit('select', visit)">Time {{ n + 1 }}</button>
  </div>
  <p v-if="step.state === 'waiting'"><RouterLink class="btn primary" :to="{ path: '/approvals', hash: `#run-${runId}` }">Answer the plan</RouterLink></p>
  <p v-if="step.error" class="error"><strong>{{ step.state === 'done' ? 'An attempt before it failed:' : 'It stopped here:' }}</strong> {{ step.error }}</p>
  <dl class="facts">
    <div v-for="[name, value] in facts" :key="name"><dt>{{ name }}</dt><dd>{{ value }}</dd></div>
  </dl>
  <ProblemNote v-if="problem" what="The details" :problem="problem" :updated-at="updatedAt" @retry="ask" />
  <p v-if="!answer && !problem" class="muted">Loading the details…</p>
  <template v-if="answer">
    <p v-if="usesModel && !answer.has_conversation && step.state !== 'running'" class="muted">
      There is no conversation of this step, so its task and the files that it read are not here. <code>platform-agent clean</code> deletes the old ones.
    </p>
    <p v-if="isEmpty && !usesModel && step.state !== 'running'" class="muted">Nothing else is recorded about this step.</p>
    <section v-if="answer.output.length">
      <h3>Result</h3>
      <template v-for="part in answer.output" :key="part.title">
        <h4>{{ part.title }}</h4>
        <p class="text">{{ part.text }}</p>
      </template>
    </section>
    <section v-if="answer.changes.length">
      <h3>{{ changesTitle }}</h3>
      <DiffView v-for="change in answer.changes" :key="change.path" :path="change.path" :diff="change.diff" />
    </section>
    <section v-if="answer.files.length">
      <h3>Files it read, in order</h3>
      <ol class="files"><li v-for="file in answer.files" :key="file"><code>{{ file }}</code></li></ol>
    </section>
    <section v-if="answer.input.length">
      <h3>Received</h3>
      <!-- Long, because it has the whole issue and the instructions. -->
      <details v-for="part in answer.input" :key="part.title" :open="part.text.length < 400">
        <summary>{{ part.title }}</summary>
        <p class="text">{{ part.text }}</p>
      </details>
    </section>
  </template>
</template>
