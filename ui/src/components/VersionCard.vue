<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'
import type { AgentRun } from '../api'
import { PULL_REQUESTS, type Average, runsText, summarize } from '../results'
import { money, STATES, when } from '../runs'

const props = defineProps<{
  runs: AgentRun[]
  now: Date
  /** The highest cost of all the versions on the page, so that their bars can be compared. */
  top: number
}>()

const FEW = 10
const isLong = ref(false)
const shown = computed(() => (isLong.value ? props.runs : props.runs.slice(0, FEW)))
const summary = computed(() => summarize(props.runs))
const pulls = computed(() =>
  (['merged', 'closed', 'open', 'unknown'] as const)
    .filter((state) => summary.value[state] || state === 'merged' || state === 'closed')
    .map((state) => `${summary.value[state]} ${PULL_REQUESTS[state]}`),
)
const from = (average: Average | null) => (average ? `average of ${runsText(average.of)}` : 'no run has it')
const width = (cost: number) => ({ width: `${props.top ? (cost / props.top) * 100 : 0}%` })
const pullUrl = (run: AgentRun) => `https://github.com/${run.repository}/pull/${run.pull_request}`
</script>

<template>
  <p class="readout"><b>{{ summary.runs }}</b> {{ summary.runs === 1 ? 'run' : 'runs' }}</p>
  <dl class="facts">
    <div>
      <dt>Cost in a run</dt>
      <dd>{{ summary.cost ? money(summary.cost.value) : 'Not known' }}<small>{{ from(summary.cost) }}</small></dd>
    </div>
    <div>
      <dt>Rounds of review</dt>
      <dd>{{ summary.reviews ? summary.reviews.value.toFixed(1) : 'Not known' }}<small>{{ from(summary.reviews) }}</small></dd>
    </div>
    <div>
      <dt>Failed</dt>
      <dd>{{ summary.failed }}<small>of {{ runsText(summary.runs) }}</small></dd>
    </div>
    <div>
      <dt>Pull requests</dt>
      <dd>{{ pulls.join(', ') }}<small>closed is without a merge</small></dd>
    </div>
  </dl>
  <table>
    <caption class="sr">Each run, from the newest</caption>
    <thead><tr><th scope="col">Run</th><th scope="col">Result</th><th scope="col">Rounds</th><th scope="col">Cost</th></tr></thead>
    <tbody>
      <tr v-for="run in shown" :key="run.id">
        <th scope="row">
          <RouterLink v-if="run.state" :to="`/runs/${encodeURIComponent(run.id)}`" :title="run.title">{{ run.issue ? `#${run.issue}` : run.id }}</RouterLink>
          <template v-else>{{ run.id }}</template>
          <small class="muted">{{ when(run.started_at, now) }}</small>
        </th>
        <td>
          <span>{{ run.state ? STATES[run.state] : 'Not recorded' }}</span>
          <a v-if="run.pull_request && run.pull_request_state" :href="pullUrl(run)" target="_blank" rel="noopener">PR {{ run.pull_request }} {{ PULL_REQUESTS[run.pull_request_state] }}<span class="sr">, in a new tab</span></a>
        </td>
        <td>{{ run.reviews ?? '–' }}</td>
        <td>{{ run.cost === null ? 'Not known' : money(run.cost) }}<i v-if="run.cost" aria-hidden="true" :style="width(run.cost)"></i></td>
      </tr>
    </tbody>
  </table>
  <button v-if="runs.length > FEW && !isLong" type="button" class="btn" @click="isLong = true">Show all the {{ runs.length }} runs</button>
</template>
