<script setup lang="ts">
import { computed, ref, useId, useTemplateRef } from 'vue'
import { RouterLink } from 'vue-router'
import { type Plan, sendAnswer } from '../api'
import { issueUrl, runPath, when } from '../runs'
import DiffView from './DiffView.vue'

const props = defineProps<{ plan: Plan; now: Date }>()
const emit = defineEmits<{ answered: [] }>()

const MAX = 4000
const text = ref('')
const problem = ref('')
const isSending = ref(false)
const id = useId()
const field = useTemplateRef<HTMLTextAreaElement>('field')

const run = computed(() => props.plan.run)
const isInQueue = computed(() => run.value.state === 'waiting')

async function send(approved: boolean) {
  if (isSending.value) return
  problem.value = ''
  if (!approved && !text.value.trim()) {
    problem.value = 'Say what has to change, so that the agent can try again.'
    field.value?.focus()
    return
  }
  isSending.value = true
  try {
    const answer = await sendAnswer(run.value.id, { plan: props.plan.code, approved, text: text.value.trim() })
    if (answer.approved !== approved) problem.value = `This ${props.plan.kind} already had another answer, and the first one counts.`
  } catch (error) {
    problem.value = `The answer was not saved: ${(error as Error).message}.`
  }
  isSending.value = false
  emit('answered')
}
</script>

<template>
  <article :id="`plan-${plan.code}`" class="panel plan" tabindex="-1" :aria-labelledby="`${id}-title`">
    <header>
      <h2 :id="`${id}-title`"><RouterLink :to="runPath(run)">{{ run.title || run.id }}</RouterLink></h2>
      <p class="muted">
        <a v-if="run.issue" :href="issueUrl(run)" target="_blank" rel="noopener">Issue #{{ run.issue }}<span class="sr">, in a new tab</span></a><template v-else>No issue</template>, {{ plan.kind }} <code>{{ plan.code }}</code>, run of {{ when(run.started_at, now) }}
      </p>
    </header>
    <p v-if="plan.title"><strong>{{ plan.title }}</strong></p>
    <p v-if="plan.summary" class="text">{{ plan.summary }}</p>
    <div v-if="plan.reply">
      <h3>What the agent did about your last answer</h3>
      <p class="text">{{ plan.reply }}</p>
    </div>
    <div v-if="plan.problems.length">
      <h3>Problems that are still open</h3>
      <ul class="files">
        <li v-for="(open, n) in plan.problems" :key="n"><code>{{ open.file }}</code><p class="text">{{ open.reason }}</p></li>
      </ul>
    </div>
    <div v-if="plan.changes.length">
      <h3>What changes</h3>
      <DiffView v-for="change in plan.changes" :key="change.path" :path="change.path" :diff="change.diff" />
    </div>
    <div v-else>
      <h3>{{ plan.kind === 'plan' ? 'Files that it will change' : 'Files' }}</h3>
      <ul v-if="plan.files.length" class="files">
        <li v-for="file in plan.files" :key="file.path"><code>{{ file.path }}</code><p class="text">{{ file.change }}</p></li>
      </ul>
      <p v-else class="muted">None.</p>
    </div>
    <p v-if="problem" :id="`${id}-problem`" class="error" role="alert">{{ problem }}</p>
    <div v-if="plan.answer" class="answered" role="status">
      <p><strong>{{ plan.answer.approved ? 'Approved' : 'Rejected' }}</strong> by {{ plan.answer.by }}, {{ when(plan.answer.at, now) }}, in {{ plan.answer.place }}</p>
      <p v-if="plan.answer.text" class="text">{{ plan.answer.text }}</p>
      <p v-if="isInQueue" class="muted">The run is in the queue. If no worker is running, use <code>platform-agent continue {{ run.id }}</code></p>
    </div>
    <form v-else @submit.prevent>
      <label :for="`${id}-text`">Message for the agent</label>
      <p :id="`${id}-help`" class="muted">Optional to approve, and necessary to reject. Your answer is also commented on the issue, where everybody who sees the repository can read it.</p>
      <textarea
        :id="`${id}-text`"
        ref="field"
        v-model="text"
        rows="3"
        :maxlength="MAX"
        :aria-describedby="problem ? `${id}-problem ${id}-help` : `${id}-help`"
        :aria-invalid="problem ? true : undefined"
      ></textarea>
      <div class="actions">
        <button type="button" class="btn primary" :aria-disabled="isSending" @click="send(true)">Approve the {{ plan.kind }}</button>
        <button type="button" class="btn" :aria-disabled="isSending" @click="send(false)">{{ plan.kind === 'plan' ? 'Reject and ask for another' : 'Reject and send it back' }}</button>
      </div>
    </form>
  </article>
</template>
