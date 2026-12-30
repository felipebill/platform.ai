<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, useTemplateRef, watch } from 'vue'
import { onBeforeRouteLeave, RouterLink } from 'vue-router'
import {
  type AgentChange,
  type AgentForm,
  type AgentOptions,
  changeAgent,
  checkAgent,
  type OpenedPullRequest,
  readAgent,
  readAgentOptions,
} from '../api'
import { LABELS } from '../agents'
import DiffView from '../components/DiffView.vue'
import ProblemNote from '../components/ProblemNote.vue'
import { count } from '../runs'

/** Without a name, it is a new agent. */
const props = defineProps<{ name?: string }>()

const form = reactive<AgentForm>({ name: '', description: '', model: 'default', prompt: '', tools: [], limits: {}, base: '' })
// What is in each field, because an empty one is the maximum of the platform.
const limits = reactive<Record<string, number | ''>>({})
const options = ref<AgentOptions | null>(null)
const loadProblem = ref('')

const change = ref<AgentChange | null>(null)
const opened = ref<OpenedPullRequest | null>(null)
const failure = ref('')
const isBusy = ref(false)
const saved = ref('')
const sheet = useTemplateRef<HTMLFormElement>('sheet')
const review = useTemplateRef<HTMLElement>('review')

const filled = (): AgentForm => ({
  ...form,
  limits: Object.fromEntries(Object.entries(limits).filter((entry): entry is [string, number] => entry[1] !== '')),
})
const now = computed(() => JSON.stringify(filled()))
const isChanged = computed(() => !!saved.value && !opened.value && now.value !== saved.value)

async function load() {
  loadProblem.value = ''
  options.value = null
  change.value = null
  failure.value = ''
  try {
    const [found, agent] = await Promise.all([readAgentOptions(), props.name ? readAgent(props.name) : null])
    if (agent) Object.assign(form, agent)
    else form.tools = [...found.tools]
    for (const { name } of found.limits) limits[name] = form.limits[name] ?? ''
    options.value = found
    saved.value = now.value
  } catch (error) {
    loadProblem.value = error instanceof TypeError ? 'nobody answers' : (error as Error).message
  }
}
void load()

// What was checked is not what is in the form any more.
watch(now, () => {
  change.value = null
  failure.value = ''
})

const problems = computed(() => new Map(change.value?.problems.map(({ field, text }) => [field, text])))
/** One that belongs to no field of the page. */
const general = computed(() =>
  (change.value?.problems ?? []).filter(({ field }) => !['name', 'description', 'model', 'prompt', 'tools'].includes(field) && !(field.replace('limits.', '') in limits)),
)
const about = (field: string, help = '') => ({
  'aria-invalid': problems.value.has(field) ? true : undefined,
  'aria-describedby': [problems.value.has(field) && `${field}-problem`, help].filter(Boolean).join(' ') || undefined,
})

async function work(action: () => Promise<void>) {
  if (isBusy.value) return
  isBusy.value = true
  failure.value = ''
  try {
    await action()
  } catch (error) {
    failure.value = error instanceof TypeError ? 'nobody answers' : (error as Error).message
  }
  isBusy.value = false
}

const check = () =>
  work(async () => {
    const asked = now.value
    const found = await checkAgent(filled())
    // The person kept writing.
    if (asked !== now.value) return
    change.value = found
    await nextTick()
    const wrong = sheet.value?.querySelector<HTMLElement>('[aria-invalid]')
    ;(wrong ?? review.value)?.focus()
  })

const open = () =>
  work(async () => {
    opened.value = await changeAgent(filled())
    await nextTick()
    review.value?.focus()
  })

const LEAVE = 'Your changes are not in a pull request yet. Leave this page?'
onBeforeRouteLeave(() => !isChanged.value || window.confirm(LEAVE))
const warn = (event: BeforeUnloadEvent) => {
  if (isChanged.value) event.preventDefault()
}
onMounted(() => window.addEventListener('beforeunload', warn))
onBeforeUnmount(() => window.removeEventListener('beforeunload', warn))
</script>

<template>
  <RouterLink class="back" to="/agents">Agents</RouterLink>
  <h1>{{ name ? `Edit ${name}` : 'New agent' }}</h1>
  <ProblemNote v-if="loadProblem" what="The agent" :problem="loadProblem" :updated-at="null" @retry="load" />
  <p v-else-if="!options" class="muted">Loading the agent…</p>

  <section v-else-if="opened" ref="review" class="panel review" tabindex="-1" aria-labelledby="opened">
    <h2 id="opened">The pull request is open</h2>
    <p><a :href="opened.url" target="_blank" rel="noopener">Review and merge #{{ opened.number }}<span class="sr">, in a new tab</span></a>. The agent is the same until then.</p>
    <div>
      <p>After the merge, in the folder of the repository:</p>
      <ol>
        <li><code>git pull</code></li>
        <li><code>python gateway/scripts/create_key.py</code>, which gives the agent a key for its model and tools</li>
        <li><code>cd agents && docker compose up -d --build</code></li>
      </ol>
    </div>
  </section>

  <template v-else>
    <p class="muted">{{ name ? 'This is the version of GitHub, which can be newer than the one that your workers use.' : 'It gets its own file and its own prompt.' }} Nothing changes before you merge the pull request.</p>
    <form ref="sheet" class="panel editor" @submit.prevent="check">
      <div v-if="!name" class="field">
        <label for="name">Name</label>
        <p id="name-help" class="muted">Small letters, numbers and hyphens, such as docs-writer. It cannot change later.</p>
        <input id="name" v-model.trim="form.name" autocomplete="off" autocapitalize="none" spellcheck="false" v-bind="about('name', 'name-help')" />
        <p v-if="problems.has('name')" id="name-problem" class="error">{{ problems.get('name') }}</p>
      </div>
      <div class="field">
        <label for="description">Description</label>
        <input id="description" v-model="form.description" maxlength="500" autocomplete="off" v-bind="about('description')" />
        <p v-if="problems.has('description')" id="description-problem" class="error">{{ problems.get('description') }}</p>
      </div>
      <div class="field">
        <label for="model">Model</label>
        <p id="model-help" class="muted">Its name in the gateway. <code>default</code> is the one in <code>gateway/config.yaml</code>.</p>
        <input id="model" v-model.trim="form.model" maxlength="200" autocomplete="off" autocapitalize="none" spellcheck="false" v-bind="about('model', 'model-help')" />
        <p v-if="problems.has('model')" id="model-problem" class="error">{{ problems.get('model') }}</p>
      </div>
      <div class="field wide">
        <label for="prompt">Prompt</label>
        <p id="prompt-help" class="muted">In Markdown. The repository is public, so do not write anything private.</p>
        <textarea id="prompt" v-model="form.prompt" v-bind="about('prompt', 'prompt-help')"></textarea>
        <p v-if="problems.has('prompt')" id="prompt-problem" class="error">{{ problems.get('prompt') }}</p>
      </div>
      <fieldset v-bind="about('tools')">
        <legend>Tools</legend>
        <label v-for="tool in options.tools" :key="tool" class="check"><input v-model="form.tools" type="checkbox" :value="tool" /><code>{{ tool }}</code></label>
        <p v-if="problems.has('tools')" id="tools-problem" class="error">{{ problems.get('tools') }}</p>
      </fieldset>
      <fieldset aria-describedby="limits-help">
        <legend>Limits each time it works</legend>
        <p id="limits-help" class="muted">An empty one is the maximum of the platform.</p>
        <div class="numbers">
          <div v-for="limit in options.limits" :key="limit.name" class="field">
            <label :for="limit.name">{{ LABELS[limit.name] ?? limit.name }}</label>
            <input :id="limit.name" v-model.number="limits[limit.name]" type="number" min="0" :step="limit.is_whole ? 1 : 'any'" v-bind="about(`limits.${limit.name}`, `${limit.name}-help`)" />
            <p :id="`${limit.name}-help`" class="muted">Up to {{ limit.name === 'max_cost' ? `US$ ${limit.maximum.toFixed(2)}` : `${count(limit.maximum)}${limit.name.endsWith('_bytes') ? ' bytes' : ''}` }}</p>
            <p v-if="problems.has(`limits.${limit.name}`)" :id="`limits.${limit.name}-problem`" class="error">{{ problems.get(`limits.${limit.name}`) }}</p>
          </div>
        </div>
      </fieldset>
      <div class="actions"><button class="btn" :class="{ primary: !change?.files.length }" :aria-disabled="isBusy">See the changes</button></div>
    </form>
    <section v-if="change" ref="review" class="panel review" tabindex="-1" aria-labelledby="changes">
      <template v-if="change.files.length">
        <h2 id="changes">What changes</h2>
        <DiffView v-for="file in change.files" :key="file.path" :path="file.path" :diff="file.diff" />
        <div class="actions"><button class="btn primary" :aria-disabled="isBusy" @click="open">Open the pull request</button></div>
      </template>
      <template v-else>
        <h2 id="changes">There is nothing to publish yet</h2>
        <p v-for="problem in general" :key="problem.text" class="error">{{ problem.text }}</p>
        <p v-if="general.length < change.problems.length">Correct the fields in red.</p>
      </template>
    </section>
    <div v-if="failure" class="problem" role="alert">
      <span><strong>It did not work:</strong> {{ failure }}. What you wrote is still here.</span>
      <button v-if="failure.includes('after you opened this page')" class="btn" @click="load">Discard it and load the newer version</button>
    </div>
  </template>
</template>
