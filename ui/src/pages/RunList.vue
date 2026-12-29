<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { type Run, type RunList, type RunState, usePolling } from '../api'
import RunRow from '../components/RunRow.vue'
import { issueUrl, isState, isWorking, needsYou, STATES } from '../runs'

const MAX = 500
const route = useRoute()
const router = useRouter()
const { answer, problem, updatedAt, ask } = usePolling<RunList>(`/api/runs?limit=${MAX}`, (found) =>
  found.runs.some(isWorking),
)

const runs = computed(() => answer.value?.runs ?? [])
const now = computed(() => updatedAt.value ?? new Date())
const urgent = computed(() => needsYou(runs.value, now.value))
const total = computed(() => Object.values(answer.value?.counts ?? {}).reduce((sum, count) => sum + count, 0))

// In the address, so that it stays after a reload and can be a bookmark.
const filter = computed(() => (isState(route.query.state) ? route.query.state : null))
const shown = computed(() => runs.value.filter((run) => !filter.value || run.state === filter.value))
const choose = (state: RunState | null) => router.replace({ query: state ? { state } : {} })

const ASK: Partial<Record<RunState, string>> = {
  'waiting for a person': 'The plan waits for your answer on the issue',
  stopped: 'Its process disappeared',
}
const reasonOf = (run: Run) => ASK[run.state] ?? `Failed${run.step ? ` in the step ${run.step}` : ''}`
const clock = (date: Readonly<Date>) => date.toLocaleTimeString('en-GB')
</script>

<template>
  <h1>Runs</h1>
  <p v-if="problem" class="problem" role="alert">
    <span v-if="answer && updatedAt"><strong>This is from {{ clock(updatedAt) }}.</strong> The server has a problem: {{ problem }}. Trying again.</span>
    <span v-else><strong>The runs did not load.</strong> The server has a problem: {{ problem }}. Is <code>platform-agent ui</code> still open?</span>
    <button class="btn" @click="ask">Try now</button>
  </p>
  <p v-if="!answer && !problem" class="muted">Loading the runs…</p>
  <template v-if="answer">
    <section class="needs" :class="{ calm: !urgent.length }" aria-labelledby="needs">
      <h2 id="needs" class="readout" aria-live="polite"><b>{{ urgent.length }}</b> <span>{{ urgent.length === 1 ? 'needs you' : 'need you' }}</span></h2>
      <ul v-if="urgent.length">
        <li v-for="run in urgent.slice(0, 5)" :key="run.id">
          <a :href="issueUrl(run)" target="_blank" rel="noopener"><small>{{ reasonOf(run) }}</small><strong>{{ run.title || run.id }}</strong></a>
        </li>
        <li v-if="urgent.length > 5"><p>And {{ urgent.length - 5 }} more in the list below.</p></li>
      </ul>
      <p v-else class="calm-text">The agents can go on without you.</p>
    </section>

    <div class="chips" role="group" aria-label="Filter by state">
      <button :aria-pressed="!filter" @click="choose(null)">All {{ total }}</button>
      <button v-for="(name, state) in STATES" :key="state" :aria-pressed="filter === state" @click="choose(state)">{{ name }} {{ answer.counts[state] ?? 0 }}</button>
    </div>
    <ul v-if="shown.length" class="runs">
      <RunRow v-for="run in shown" :key="run.id" :run="run" :now="now" />
    </ul>
    <p v-else class="empty">{{ filter ? 'No run in this state.' : 'No run yet. Put the label "agent" on an issue to start the first one.' }}</p>
    <p v-if="total > runs.length" class="muted">Only {{ runs.length }} of {{ total }} runs are here.</p>
  </template>
</template>
