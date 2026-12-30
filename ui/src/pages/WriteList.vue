<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { CALM_MS, usePolling, type Write, type WriteList, type WriteState } from '../api'
import ProblemNote from '../components/ProblemNote.vue'
import { runPath, when } from '../runs'

/** What needs a look comes first, as in the list. */
const STATES: Record<WriteState, string> = { failed: 'Failed', started: 'Unknown', done: 'Done' }
const PAGE = 100
const MAX = 500
// The value of the option, because an empty agent is the source, or a person in the pages.
const ALL = 'all agents'

const route = useRoute()
const router = useRouter()
const text = (value: unknown) => (typeof value === 'string' ? value : null)
// In the address, so that they stay after a reload and can be a bookmark.
const run = computed(() => text(route.query.run) || null)
const agent = computed(() => text(route.query.agent))
const state = computed(() => (Object.hasOwn(STATES, String(route.query.state)) ? (route.query.state as WriteState) : null))
const limit = ref(PAGE)

function path() {
  const sent = new URLSearchParams({ limit: String(limit.value) })
  for (const [name, value] of Object.entries({ run: run.value, agent: agent.value, state: state.value }))
    if (value !== null) sent.set(name, value)
  return `/api/writes?${sent}`
}
const { answer, problem, updatedAt, ask } = usePolling<WriteList>(path, () => CALM_MS)
watch([run, agent, state], () => (limit.value = PAGE))
watch(path, ask)

const now = computed(() => updatedAt.value ?? new Date())
const total = computed(() => Object.values(answer.value?.counts ?? {}).reduce((sum, count) => sum + count, 0))
const matching = computed(() => (state.value ? (answer.value?.counts[state.value] ?? 0) : total.value))

/** `undefined` takes the filter away. */
const choose = (change: Record<string, string | undefined>) => router.replace({ query: { ...route.query, ...change } })
function chooseAgent(event: Event) {
  const { value } = event.target as HTMLSelectElement
  choose({ agent: value === ALL ? undefined : value })
}
/** Only a page of GitHub, whatever the record says. */
const linkOf = (write: Write) => (write.result.startsWith('https://github.com/') ? write.result : undefined)
</script>

<template>
  <h1>Writes</h1>
  <p class="muted">All that the platform wrote to GitHub. What failed, or has no answer, comes first.</p>
  <ProblemNote v-if="problem" what="The writes" :problem="problem" :updated-at="updatedAt" @retry="ask" />
  <p v-if="!answer && !problem" class="muted">Loading the writes…</p>
  <template v-if="answer">
    <p v-if="run">Only of the run <RouterLink :to="runPath({ id: run })"><code>{{ run }}</code></RouterLink>. <button type="button" class="btn" @click="choose({ run: undefined })">Show all the runs</button></p>
    <div class="filters">
      <div class="chips" role="group" aria-label="Filter by result">
        <button :aria-pressed="!state" @click="choose({ state: undefined })">All {{ total }}</button>
        <button v-for="(name, one) in STATES" :key="one" :aria-pressed="state === one" @click="choose({ state: one })">{{ name }} {{ answer.counts[one] ?? 0 }}</button>
      </div>
      <label for="agent">Agent</label>
      <select id="agent" :value="agent ?? ALL" @change="chooseAgent">
        <option :value="ALL">All</option>
        <option v-if="agent && !answer.agents.includes(agent)" :value="agent">{{ agent }}</option>
        <option v-for="name in answer.agents" :key="name" :value="name">{{ name || 'None, such as the source' }}</option>
      </select>
    </div>
    <ul v-if="answer.writes.length" class="runs writes">
      <li v-for="write in answer.writes" :key="write.id" :data-state="write.state">
        <strong class="result">{{ STATES[write.state] }}</strong>
        <div class="what">
          <p>
            <span class="kind">{{ write.kind }}</span>&nbsp;<a v-if="linkOf(write)" :href="linkOf(write)" target="_blank" rel="noopener">{{ write.target }}<span class="sr">, in a new tab</span></a><template v-else>{{ write.target }}</template>
          </p>
          <small>
            <template v-if="write.run_id">run <RouterLink v-if="write.has_page" :to="runPath({ id: write.run_id })">{{ write.run_id }}</RouterLink><template v-else>{{ write.run_id }}</template>, step {{ write.step }}, {{ write.agent }}</template><template v-else>{{ write.step === 'ui' ? 'a person in the pages' : 'the source' }}</template>, {{ when(write.created_at, now) }}<template v-if="write.attempts > 1">, {{ write.attempts }} attempts</template>
          </small>
          <p v-if="write.state === 'failed'" class="reason">{{ write.error }}</p>
          <p v-if="write.state === 'started'" class="reason">There was no answer yet. If the process stopped, the run looks on GitHub when it continues.</p>
        </div>
      </li>
    </ul>
    <p v-else class="empty">{{ total || run || agent !== null ? 'No write with these filters.' : 'Nothing was written to GitHub yet.' }}</p>
    <button v-if="matching > answer.writes.length && limit < MAX" type="button" class="btn more" @click="limit += PAGE">Show more</button>
    <p v-if="matching > answer.writes.length" class="muted">Only {{ answer.writes.length }} of {{ matching }} writes are here.</p>
  </template>
</template>
