<script setup lang="ts">
import { computed } from 'vue'
import type { Attempt, Run } from '../api'
import { count, money, when } from '../runs'
import StateTag from './StateTag.vue'

const props = defineProps<{ run: Run; attempts: Attempt[]; now: Date }>()

/** The runs from before the attempts were recorded can have calls that nobody can explain. */
const unknownCalls = computed(() => props.run.calls - props.attempts.reduce((sum, { calls }) => sum + calls, 0))
const notStarted = computed(() => !props.attempts.length && !unknownCalls.value && props.run.state === 'waiting')
const newestFirst = computed(() => [...props.attempts].reverse())
const endOf = ({ state, ended_at }: Attempt) =>
  ended_at ? when(ended_at, props.now) : state === 'running' ? 'Still working' : 'Unknown'
</script>

<template>
  <p v-if="notStarted" class="muted">No attempt started yet.</p>
  <template v-else>
    <ol v-if="attempts.length" class="attempts">
      <li v-for="attempt in newestFirst" :key="attempt.id">
        <p class="name"><strong>Attempt {{ attempt.number }}</strong> <StateTag :state="attempt.state === 'disappeared' ? 'stopped' : attempt.state" /></p>
        <p v-if="attempt.state === 'disappeared'">Its {{ attempt.kind === 'worker' ? 'worker' : 'process' }} disappeared, and never said how it ended.</p>
        <p v-else-if="attempt.reason" class="reason">{{ attempt.reason }}</p>
        <dl class="facts">
          <div><dt>Worker</dt><dd>{{ attempt.worker }}<small v-if="attempt.kind === 'terminal'">in a terminal</small></dd></div>
          <div><dt>Commit of the code</dt><dd :title="attempt.commit ?? undefined">{{ attempt.commit?.slice(0, 12) ?? 'Unknown' }}<small v-if="attempt.has_changes">with changes that are not in it</small></dd></div>
          <div><dt>Platform</dt><dd>{{ attempt.platform }}</dd></div>
          <div><dt>Started</dt><dd>{{ when(attempt.started_at, now) }}</dd></div>
          <div><dt>Ended</dt><dd>{{ endOf(attempt) }}</dd></div>
          <div><dt>Calls to the model</dt><dd>{{ count(attempt.calls) }}</dd></div>
          <div><dt>Cost</dt><dd>{{ money(attempt.cost) }}</dd></div>
        </dl>
      </li>
    </ol>
    <p v-if="!attempts.length" class="muted">This run is from before the attempts were recorded, so its workers and the commit of their code are unknown.</p>
    <p v-else-if="unknownCalls > 0" class="muted">{{ unknownCalls }} {{ unknownCalls === 1 ? 'call' : 'calls' }} to the model came before the attempts were recorded, so their worker and commit are unknown.</p>
  </template>
</template>
