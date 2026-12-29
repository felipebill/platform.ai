<script setup lang="ts">
import { computed, nextTick, onScopeDispose, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { type RunDetails, usePolling } from '../api'
import MessageCard from '../components/MessageCard.vue'
import ProblemNote from '../components/ProblemNote.vue'
import SkeletonLines from '../components/SkeletonLines.vue'
import StateTag from '../components/StateTag.vue'
import { byStep, useConversation } from '../conversation'
import { count, pauseFor, runPath } from '../runs'

const props = defineProps<{ id: string }>()
const details = usePolling<RunDetails>(`/api/runs/${encodeURIComponent(props.id)}`, ({ run }) => pauseFor([run]))
const run = computed(() => details.answer.value?.run)
const isWorking = computed(() => run.value?.state === 'running' || run.value?.state === 'waiting')

const { messages, last, hasEarlier, hasLater, problem, isAsking, start, showEarlier, showLater, follow, retry } = useConversation(props.id)
const groups = computed(() => byStep(messages.value))
// The last answer comes with the end of the run, so nothing of it is missing.
watch(details.updatedAt, follow)

const route = useRoute()
const router = useRouter()
const search = computed(() => (typeof route.query.search === 'string' ? route.query.search : ''))
const chosen = computed(() => Number(/^#message-(\d{1,9})$/.exec(route.hash)?.[1] ?? 0))

/** A link can have the number of a result, which is inside its call. */
const nearest = () => messages.value.findLast(({ number }) => number <= chosen.value) ?? messages.value[0]
async function show() {
  await nextTick()
  const card = document.getElementById(`message-${nearest()?.number}`)
  card?.focus({ preventScroll: true })
  card?.scrollIntoView({ block: 'start' })
}
const isHere = () => messages.value.length > 0 && chosen.value >= messages.value[0]!.number && chosen.value <= messages.value.at(-1)!.number
watch(
  [search, chosen],
  async ([wanted, number], [before]) => {
    if (wanted !== before || !isHere()) {
      await start({ search: wanted, from: number || 1 })
      // The number is after the last message.
      if (number && !messages.value.length && last.value?.is_recorded) await start({ search: wanted, from: 'end' })
    }
    if (number) await show()
  },
  { immediate: true },
)

const text = ref(search.value)
watch(search, (now) => {
  if (now !== text.value.trim()) text.value = now
})
let timer: ReturnType<typeof setTimeout> | undefined
function find() {
  clearTimeout(timer)
  const wanted = text.value.trim()
  if (wanted !== search.value) void router.replace({ query: wanted ? { search: wanted } : {} })
}
function findSoon() {
  clearTimeout(timer)
  timer = setTimeout(find, 300)
}
onScopeDispose(() => clearTimeout(timer))

const summary = computed(() => {
  if (!last.value?.is_recorded) return ''
  const amount = last.value.count
  const name = amount === 1 ? 'message' : 'messages'
  if (search.value) return `${count(amount)} ${name} with “${search.value}”`
  return `${count(messages.value.length)} of ${count(amount)} ${name}`
})
/** The button can go away, and the keyboard must not start again from the top. */
async function grow(load: () => Promise<void>, side: 0 | -1) {
  if (isAsking.value) return
  const edge = messages.value.at(side)?.number
  await load()
  await nextTick()
  if (document.activeElement === document.body) document.getElementById(`message-${edge}`)?.focus({ preventScroll: true })
}
function goToEnd() {
  void start({ search: search.value, from: 'end' }).then(async () => {
    await nextTick()
    const card = document.getElementById(`message-${messages.value.at(-1)?.number}`)
    card?.focus({ preventScroll: true })
    card?.scrollIntoView({ block: 'end' })
  })
}
function tryNow() {
  void retry()
  void details.ask()
}
watch(run, (found) => {
  if (found?.title) document.title = `Conversation of ${found.title}, platform.ai`
})
</script>

<template>
  <RouterLink class="back" :to="run ? runPath(run) : `/runs/${encodeURIComponent(id)}`">The run</RouterLink>
  <header class="title">
    <StateTag v-if="run" :state="run.state" />
    <h1>Conversation</h1>
    <p class="muted">{{ run?.title || id }}</p>
  </header>
  <ProblemNote v-if="problem || details.problem.value" what="The conversation" :problem="problem || details.problem.value" :updated-at="last && details.updatedAt.value" @retry="tryNow" />

  <template v-if="!last && !problem">
    <p class="sr" role="status">Loading the conversation…</p>
    <div class="panel"><SkeletonLines :widths="['30%', '92%', '85%', '60%', '30%', '88%', '70%']" /></div>
  </template>
  <template v-if="last?.is_recorded">
    <form class="find" role="search" @submit.prevent="find">
      <label for="search">Search in the conversation</label>
      <input id="search" v-model="text" type="search" maxlength="200" autocomplete="off" @input="findSoon" />
      <button v-if="hasLater" type="button" class="btn" @click="goToEnd">Go to the end</button>
    </form>
    <p class="muted" role="status">{{ summary }}</p>
    <p v-if="!messages.length" class="empty">No message has this text. The search looks at the texts, and at the input and output of the tools.</p>
    <button v-if="hasEarlier" class="btn more" :aria-disabled="isAsking" @click="grow(showEarlier, 0)">Show earlier messages</button>
    <section v-for="group in groups" :key="group.messages[0]!.number" class="panel talk">
      <h2>{{ group.step }}</h2>
      <MessageCard
        v-for="message in group.messages"
        :key="message.number"
        :message="message"
        :run-id="id"
        :search="search"
        :is-chosen="message.number === chosen"
        :is-working="isWorking"
      />
    </section>
    <button v-if="hasLater" class="btn more" :aria-disabled="isAsking" @click="grow(showLater, -1)">Show more messages</button>
    <p v-else-if="isWorking && !search" class="muted">The run is still at work. New messages appear here.</p>
  </template>
  <div v-else-if="last && run" class="empty">
    <p v-if="run.calls"><strong>The conversation of this run was deleted.</strong></p>
    <p v-if="run.calls"><code>platform-agent clean</code> deletes the ones without activity in the last 90 days, or in the days of <code>PLATFORM_CONVERSATION_DAYS</code>. <RouterLink :to="runPath(run)">The steps, the cost and the result</RouterLink> are still here.</p>
    <p v-else-if="isWorking">No agent said anything yet. The messages appear here.</p>
    <p v-else>No agent worked in this run, so it has no conversation.</p>
  </div>
</template>
