<script setup lang="ts">
import { computed, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { BUSY_MS, CALM_MS, type StepDetails, usePolling } from '../api'
import { kindName, type Visit, visitName } from '../timeline'
import { conversationPath, count, duration, money, when } from '../runs'
import DiffView from './DiffView.vue'
import PageSection from './PageSection.vue'
import ProblemNote from './ProblemNote.vue'
import SkeletonLines from './SkeletonLines.vue'

const props = defineProps<{
  runId: string
  /** From 1, among all the steps of the run. */
  number: number
  visit: Visit
  isOver: boolean
}>()
const step = computed(() => props.visit.step)

const { answer, problem, updatedAt, ask } = usePolling<StepDetails>(
  `/api/runs/${encodeURIComponent(props.runId)}/steps/${props.number}`,
  // What a step changed is known only after the next one.
  () => (step.value.state === 'running' ? BUSY_MS : props.isOver ? null : CALM_MS),
)
watch([() => step.value.state, () => step.value.attempts, () => props.isOver], () => ask())

const usesModel = computed(() => props.visit.kind === 'model' || step.value.calls > 0)
const facts = computed(() => {
  const { started_at, seconds, attempts, agent, calls, cost, tokens, ...kinds } = step.value
  const found: [string, string][] = [
    ['Started', when(started_at, new Date())],
    ['Time working', duration({ seconds, calls: 0 }).replace('Not started', 'Still going')],
    ['Attempts', String(attempts)],
  ]
  if (!usesModel.value) return found
  found.push(['Cost', money(cost)], ['Calls to the model', String(calls)])
  if (agent) found.unshift(['Agent', agent])
  const known = (amount: number | null) => (amount === null ? 'Not recorded' : count(amount))
  if (kinds.input_tokens === null) found.push(['Tokens', count(tokens)])
  else
    found.push(
      ['Tokens in', known(kinds.input_tokens)],
      ['From the cache', known(kinds.cached_tokens)],
      ['Tokens out', known(kinds.output_tokens)],
    )
  return found
})
const isEmpty = computed(() => {
  const found = answer.value
  return found && ![found.input, found.output, found.files, found.changes].some((list) => list.length)
})
const changesTitle = computed(() => {
  if (step.value.step !== 'publish') return 'What it changed'
  return step.value.state === 'done' ? 'What it published' : 'What it has to publish'
})
const some = (amount: number, name: string) => `${amount} ${name}${amount === 1 ? '' : 's'}`
/** What the pages show in a diff, without the two lines with the path. */
const changesNote = computed(() => {
  const lines = (answer.value?.changes ?? []).flatMap(({ diff }) => diff.split('\n').slice(2))
  const starting = (mark: string) => lines.filter((line) => line.startsWith(mark)).length
  return `${some(answer.value?.changes.length ?? 0, 'file')}, +${starting('+')} −${starting('-')}`
})
</script>

<template>
  <PageSection name="step" :title="visitName(visit)" :note="`${kindName(visit.kind) || 'No longer in the graph'}, ${step.state}`">
    <p v-if="step.state === 'waiting'"><RouterLink class="btn primary" :to="{ path: '/approvals', hash: `#run-${runId}` }">Answer the plan</RouterLink></p>
    <p v-if="step.error" class="error"><strong>{{ step.state === 'done' ? 'An attempt before it failed:' : 'It stopped here:' }}</strong> {{ step.error }}</p>
    <dl class="facts">
      <div v-for="[name, value] in facts" :key="name"><dt>{{ name }}</dt><dd>{{ value }}</dd></div>
    </dl>
    <ProblemNote v-if="problem" what="The details" :problem="problem" :updated-at="updatedAt" @retry="ask" />
    <template v-if="answer">
      <p v-if="usesModel && !answer.first_message && step.state !== 'running'" class="muted">
        There is no conversation of this step, so its task and the files that it read are not here. <code>platform-agent clean</code> deletes the old ones.
      </p>
      <p v-if="answer.first_message"><RouterLink :to="conversationPath(runId, answer.first_message)">Read the conversation of this step</RouterLink></p>
      <p v-if="isEmpty && !usesModel && step.state !== 'running'" class="muted">Nothing else is recorded about this step.</p>
    </template>
  </PageSection>
  <template v-if="!answer && !problem">
    <p class="sr" role="status">Loading the details…</p>
    <PageSection name="result" title="Result"><SkeletonLines :widths="['92%', '70%']" /></PageSection>
  </template>
  <template v-if="answer">
    <PageSection v-if="answer.output.length" name="result" title="Result">
      <div v-for="part in answer.output" :key="part.title">
        <h3>{{ part.title }}</h3>
        <p class="text">{{ part.text }}</p>
      </div>
    </PageSection>
    <PageSection v-if="answer.changes.length" name="changes" :title="changesTitle" :note="changesNote">
      <DiffView v-for="change in answer.changes" :key="change.path" :path="change.path" :diff="change.diff" />
    </PageSection>
    <PageSection v-if="answer.files.length" name="files" title="Files it read, in order" :note="some(answer.files.length, 'file')" is-closed>
      <ol class="files"><li v-for="file in answer.files" :key="file"><code>{{ file }}</code></li></ol>
    </PageSection>
    <!-- Long, because it has the whole issue and the instructions. -->
    <PageSection v-if="answer.input.length" name="received" title="Received" :note="some(answer.input.length, 'text')" is-closed>
      <details v-for="part in answer.input" :key="part.title" :open="part.text.length < 400">
        <summary>{{ part.title }}</summary>
        <p class="text">{{ part.text }}</p>
      </details>
    </PageSection>
  </template>
</template>
