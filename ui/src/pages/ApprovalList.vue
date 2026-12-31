<script setup lang="ts">
import { computed, nextTick, watch } from 'vue'
import { useRoute } from 'vue-router'
import { type Plan, usePolling } from '../api'
import PlanCard from '../components/PlanCard.vue'
import ProblemNote from '../components/ProblemNote.vue'
import { pauseFor } from '../runs'

const { answer, problem, updatedAt, ask } = usePolling<Plan[]>('/api/plans', (plans) =>
  pauseFor(plans.map(({ run }) => run)),
)
const now = computed(() => updatedAt.value ?? new Date())
const waiting = computed(() => (answer.value ?? []).filter((plan) => !plan.answer))
const answered = computed(() => (answer.value ?? []).filter((plan) => plan.answer))

const cardOf = (plan: Plan) => document.getElementById(`plan-${plan.code}`)

/** The buttons go away and the card changes its place, and the keyboard must not start again from the top. */
async function showAnswer(plan: Plan) {
  await ask()
  await nextTick()
  if (document.activeElement === document.body) cardOf(plan)?.focus()
}

// The links of the other pages come to what waits in one run. It is not here before the answer of the server.
const route = useRoute()
const stop = watch(answer, async (plans) => {
  if (!plans) return
  stop()
  await nextTick()
  // A run can have older plans, and the one that waits comes first.
  const plan = plans.find(({ run }) => route.hash === `#run-${run.id}`)
  const card = plan && cardOf(plan)
  if (!card) return
  card.focus({ preventScroll: true })
  card.scrollIntoView({ block: 'start' })
})
</script>

<template>
  <h1>Approvals</h1>
  <ProblemNote v-if="problem" what="The approvals" :problem="problem" :updated-at="updatedAt" @retry="ask" />
  <p v-if="!answer && !problem" class="muted">Loading the approvals…</p>
  <template v-if="answer">
    <p class="sr" aria-live="polite">{{ waiting.length }} {{ waiting.length === 1 ? 'approval waits' : 'approvals wait' }} for you</p>
    <p v-if="!waiting.length" class="empty">Nothing waits for you. A plan or a change appears here when the pipeline of its run has an approval, such as after <code>platform-agent run --issue 12 --plan</code>.</p>
    <!-- One list, so that a card stays the same when its plan gets an answer. -->
    <template v-for="(plan, n) in [...waiting, ...answered]" :key="plan.code">
      <h2 v-if="n === waiting.length" class="between">Answered in the last 7 days</h2>
      <PlanCard :plan="plan" :now="now" @answered="showAnswer(plan)" />
    </template>
  </template>
</template>
