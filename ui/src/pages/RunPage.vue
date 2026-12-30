<script setup lang="ts">
import { computed, nextTick, ref, useTemplateRef, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { type Graph, type RunDetails, usePolling } from '../api'
import AttemptList from '../components/AttemptList.vue'
import PageSection from '../components/PageSection.vue'
import ProblemNote from '../components/ProblemNote.vue'
import RunSkeleton from '../components/RunSkeleton.vue'
import RunTimeline from '../components/RunTimeline.vue'
import StepPanel from '../components/StepPanel.vue'
import StopCard from '../components/StopCard.vue'
import StateTag from '../components/StateTag.vue'
import { conversationPath, duration, issueUrl, money, nextAttempt, pauseFor, pullRequestUrl, STATES, when, writesPath } from '../runs'
import { tell } from '../timeline'

const props = defineProps<{ id: string }>()
const details = usePolling<RunDetails>(`/api/runs/${encodeURIComponent(props.id)}`, ({ run }) => pauseFor([run]))
// It only changes with the program, so one answer is enough.
const graph = usePolling<Graph>('/api/graph', () => null)

const run = computed(() => details.answer.value?.run)
const problem = computed(() => details.problem.value || graph.problem.value)
const updatedAt = details.updatedAt
const now = computed(() => updatedAt.value ?? new Date())
const isOver = computed(() => ['finished', 'cancelled'].includes(run.value?.state ?? ''))
const timeline = computed(() => tell(details.answer.value?.steps ?? [], graph.answer.value))
const visits = computed(() => timeline.value.visits)
const news = computed(() => {
  const last = visits.value.at(-1)
  return run.value ? `${STATES[run.value.state]}${last && !isOver.value ? `, step ${last.step.step}` : ''}` : ''
})

const route = useRoute()
const router = useRouter()
/** From 1. Without a choice in the address, the page follows the last step. */
const selected = computed(() => {
  const chosen = Number(route.query.step)
  return Number.isInteger(chosen) && chosen >= 1 && chosen <= visits.value.length ? chosen : visits.value.length
})
const select = (number: number) =>
  router.replace({ query: number === visits.value.length ? {} : { step: number } })
const stepsNote = computed(() => {
  const amount = visits.value.length
  const isDone = visits.value.every(({ step }) => step.state === 'done')
  return `${amount} ${amount === 1 ? 'step' : 'steps'}${isDone && isOver.value ? ', all done' : ''}`
})

const attempts = computed(() => details.answer.value?.attempts ?? [])
const stop = computed(() => details.answer.value?.stop)
const wasContinued = ref(false)
const queue = useTemplateRef<HTMLElement>('queue')
/** The button goes away, and the keyboard must not start again from the top. */
async function showQueue(isNew: boolean) {
  wasContinued.value = !isNew
  await details.ask()
  await nextTick()
  if (document.activeElement === document.body) queue.value?.focus()
}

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
  <h1 v-if="!run" :class="{ sr: !problem }">Run {{ id }}</h1>
  <template v-if="!run && !problem">
    <p class="sr" role="status">Loading the run…</p>
    <RunSkeleton />
  </template>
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
      <p v-if="run.retry">{{ nextAttempt(run.retry) }}</p>
    </header>
    <p class="sr" aria-live="polite">{{ news }}</p>
    <dl class="facts">
      <div><dt>Started</dt><dd>{{ when(run.started_at, now) }}</dd></div>
      <div><dt>Time working</dt><dd>{{ duration(run) }}</dd></div>
      <div><dt>Cost</dt><dd>{{ money(run.cost) }}</dd></div>
      <div><dt>Calls to the model</dt><dd>{{ run.calls }}</dd></div>
    </dl>
    <p v-if="wasContinued" role="status">It had already continued, so nothing else was sent.</p>
    <p v-if="run.state === 'waiting'" ref="queue" class="panel queue" tabindex="-1">The run is in the queue, and a worker takes it. If none is running, start them with <code>bash up.sh</code> in the folder <code>agents</code>.</p>
    <StopCard v-if="stop" :run="run" :stop="stop" @continued="showQueue" />
    <div v-if="run.calls || !run.dry_run" class="actions">
      <RouterLink v-if="run.calls" class="btn" :to="conversationPath(id)">Read the conversation</RouterLink>
      <RouterLink v-if="!run.dry_run" class="btn" :to="writesPath(id)">See what it wrote to GitHub</RouterLink>
    </div>
    <div class="panel sheet">
      <PageSection name="steps" title="Steps" :note="visits.length ? stepsNote : ''">
        <p v-if="!visits.length" class="muted">{{ isOver ? 'This run is from before the steps were recorded.' : 'No step started yet.' }}</p>
        <RunTimeline v-else :timeline="timeline" :selected="selected" :is-over="isOver" @select="select" />
      </PageSection>
      <StepPanel v-if="visits.length" :key="selected" :run-id="id" :number="selected" :visit="visits[selected - 1]!" :is-over="isOver" />
      <PageSection name="attempts" title="Attempts of the run" :note="attempts.length ? String(attempts.length) : ''" is-closed>
        <AttemptList :run="run" :attempts="attempts" :now="now" />
      </PageSection>
    </div>
  </template>
</template>
