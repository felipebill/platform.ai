<script setup lang="ts">
import { computed } from 'vue'
import type { Run } from '../api'
import { duration, issueUrl, money, pullRequestUrl, when } from '../runs'
import StateTag from './StateTag.vue'

const props = defineProps<{ run: Run; now: Date }>()

const place = computed(() => {
  const { state, step } = props.run
  if (!step || !['running', 'failed', 'stopped', 'cancelled'].includes(state)) return ''
  return state === 'running' ? `in the step ${step}` : `stopped in the step ${step}`
})
</script>

<template>
  <li>
    <div class="what">
      <StateTag :state="run.state" />
      <a :href="issueUrl(run)" target="_blank" rel="noopener">{{ run.title || run.id }}<span class="sr">, issue on GitHub, in a new tab</span></a>
      <small>
        #{{ run.issue ?? '?' }}, {{ run.agent }}, {{ when(run.started_at, now) }}<template v-if="place">, {{ place }}</template><template v-if="run.dry_run">, dry run</template>
      </small>
      <p v-if="run.reason" class="reason">{{ run.reason }}</p>
    </div>
    <span class="num"><span class="sr">Time: </span>{{ duration(run) }}</span>
    <span class="num"><span class="sr">Cost: </span>{{ money(run.cost) }}</span>
    <a v-if="run.pull_request" class="pr" :href="pullRequestUrl(run)" target="_blank" rel="noopener">PR {{ run.pull_request }}<span class="sr">, in a new tab</span></a>
    <span v-else class="pr" aria-hidden="true"></span>
  </li>
</template>
