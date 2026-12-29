<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import type { Run } from '../api'
import { duration, issueUrl, money, nextAttempt, pullRequestUrl, runPath, when } from '../runs'
import StateTag from './StateTag.vue'

const props = defineProps<{ run: Run; now: Date }>()

const place = computed(() => {
  const { state, step } = props.run
  if (!step || !['running', 'trying again', 'failed', 'stopped', 'cancelled'].includes(state)) return ''
  return state === 'running' || state === 'trying again' ? `in the step ${step}` : `stopped in the step ${step}`
})
</script>

<template>
  <li>
    <div class="what">
      <StateTag :state="run.state" />
      <RouterLink :to="runPath(run)">{{ run.title || run.id }}</RouterLink>
      <small>
        <a v-if="run.issue" :href="issueUrl(run)" target="_blank" rel="noopener"><span class="sr">Issue </span>#{{ run.issue }}<span class="sr"> on GitHub, in a new tab</span></a><template v-else>No issue</template>, {{ run.agent }}, {{ when(run.started_at, now) }}<template v-if="place">, {{ place }}</template><template v-if="run.dry_run">, dry run</template>
      </small>
      <p v-if="run.reason" class="reason">{{ run.reason }}</p>
      <small v-if="run.retry">{{ nextAttempt(run.retry) }}</small>
    </div>
    <span class="num"><span class="sr">Time: </span>{{ duration(run) }}</span>
    <span class="num"><span class="sr">Cost: </span>{{ money(run.cost) }}</span>
    <a v-if="run.pull_request" class="pr" :href="pullRequestUrl(run)" target="_blank" rel="noopener">PR {{ run.pull_request }}<span class="sr">, in a new tab</span></a>
    <span v-else class="pr" aria-hidden="true"></span>
  </li>
</template>
