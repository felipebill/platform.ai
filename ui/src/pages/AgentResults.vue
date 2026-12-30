<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { type AgentResults, CALM_MS, usePolling } from '../api'
import ProblemNote from '../components/ProblemNote.vue'
import VersionCard from '../components/VersionCard.vue'
import { runsText } from '../results'

const props = defineProps<{ name: string }>()
const { answer, problem, updatedAt, ask } = usePolling<AgentResults>(
  `/api/agents/${encodeURIComponent(props.name)}/results`,
  () => CALM_MS,
)
const now = computed(() => updatedAt.value ?? new Date())

// The runs from before the versions were recorded have none.
const NONE = 'not-recorded'
const versions = computed(() => (answer.value?.versions ?? []).map(({ version, runs }) => ({ key: version ?? NONE, runs })))
const nameOf = (key: string) => {
  if (key === NONE) return 'Version not recorded'
  return key === answer.value?.current ? `${key} (current)` : key
}

const route = useRoute()
const router = useRouter()
const SIDES = ['left', 'right'] as const
/** What the address says or, without it, the two versions that worked last. */
const sides = computed(() =>
  SIDES.slice(0, versions.value.length).map((side, n) => ({
    side,
    chosen: versions.value.find(({ key }) => key === route.query[side]) ?? versions.value[n]!,
  })),
)
const choose = (side: string, event: Event) =>
  router.replace({ query: { ...route.query, [side]: (event.target as HTMLSelectElement).value } })
const top = computed(() => Math.max(0, ...sides.value.flatMap(({ chosen }) => chosen.runs.map((run) => run.cost ?? 0))))
</script>

<template>
  <RouterLink class="back" to="/agents">Agents</RouterLink>
  <h1>Results of {{ name }}</h1>
  <ProblemNote v-if="problem" what="The results" :problem="problem" :updated-at="updatedAt" @retry="ask" />
  <p v-if="!answer && !problem" class="muted">Loading the results…</p>
  <template v-if="answer">
    <p v-if="!versions.length" class="empty">This agent did not work in any run yet.</p>
    <p v-else-if="versions.length > 1"><strong>Each version worked on different issues</strong>, so these numbers do not say which one is better.</p>
    <p v-else class="muted">Only one version has runs. The next one appears next to it.</p>
    <p v-if="versions.length && answer.current && !versions.some(({ key }) => key === answer!.current)" class="muted">The current version, <code>{{ answer.current }}</code>, has no run yet.</p>
    <div class="versus">
      <section v-for="{ side, chosen } in sides" :key="side" class="panel results" :aria-label="nameOf(chosen.key)">
        <h2 v-if="versions.length < 3">{{ nameOf(chosen.key) }}</h2>
        <div v-else class="choice">
          <label :for="`version-${side}`">Version</label>
          <select :id="`version-${side}`" :value="chosen.key" @change="choose(side, $event)">
            <option v-for="{ key, runs } in versions" :key="key" :value="key">{{ nameOf(key) }}, {{ runsText(runs.length) }}</option>
          </select>
        </div>
        <VersionCard :key="chosen.key" :runs="chosen.runs" :now="now" :top="top" />
      </section>
    </div>
    <p v-if="versions.length" class="muted">The cost is only of this agent. The rounds, the failures and the pull requests are of the whole run, where other agents worked too. Dry runs do not count.</p>
  </template>
</template>
