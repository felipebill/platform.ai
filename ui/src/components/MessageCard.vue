<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import type { RunMessage } from '../api'
import { author, fields, has, target } from '../conversation'
import { conversationPath, count, money, when } from '../runs'
import MarkedText from './MarkedText.vue'

const props = defineProps<{ message: RunMessage; runId: string; search: string; isChosen: boolean; isWorking: boolean }>()

// The instructions and the task can have whole files.
const LONG = 1_200
const isLong = computed(() => ['system', 'user'].includes(props.message.role) && props.message.text.length > LONG)
const asked = computed(() => props.message.asked - (props.message.kind === 'message' ? props.message.tools.length : 0))
const answer = computed(() => (props.message.role === 'assistant' ? fields(props.message.text) : ''))
const time = computed(() => new Date(props.message.at).toLocaleTimeString('en-GB'))
const spent = computed(() => {
  const { cost, input_tokens, output_tokens, cached_tokens } = props.message
  const found = cost === null ? [] : [money(cost)]
  if (input_tokens !== null) found.push(`${count(input_tokens)} tokens in${cached_tokens ? `, ${count(cached_tokens)} from the cache` : ''}`)
  if (output_tokens !== null) found.push(`${count(output_tokens)} out`)
  return found.join(', ')
})
const isAnswer = computed(() => props.message.kind === 'message')
</script>

<template>
  <article :id="`message-${message.number}`" class="message" :class="{ chosen: isChosen }" :data-kind="message.role || message.kind" tabindex="-1">
    <header>
      <h3>{{ author(message) }}</h3>
      <time :datetime="message.at" :title="when(message.at, new Date())">{{ time }}</time>
      <span v-if="message.total_cost !== null" class="total">{{ money(message.total_cost) }} so far</span>
      <RouterLink class="number" :to="conversationPath(runId, message.number)"><span class="sr">Link to message </span>#{{ message.number }}</RouterLink>
    </header>
    <p v-if="asked > 0 && !message.text" class="muted">Asked for {{ asked }} {{ asked === 1 ? 'tool' : 'tools' }}.</p>
    <details v-if="isLong" :open="!!search && has(message.text, search)">
      <summary>Show the text, {{ count(message.text.length) }} characters</summary>
      <p class="text"><MarkedText :text="message.text" :search="search" /></p>
    </details>
    <pre v-else-if="answer" tabindex="0" :aria-label="`Answer of ${message.agent}`"><MarkedText :text="answer" :search="search" /></pre>
    <p v-else-if="message.text" class="text" :class="{ error: message.kind === 'error' }"><MarkedText :text="message.text" :search="search" /></p>
    <details
      v-for="(tool, n) in message.tools"
      :key="n"
      class="tool"
      :open="!!search && [tool.input, tool.output ?? ''].some((text) => has(text, search))"
    >
      <summary><template v-if="isAnswer">Final answer, </template><strong>{{ tool.name }}</strong> <code>{{ target(tool.input) }}</code></summary>
      <h4>Input</h4>
      <pre tabindex="0" :aria-label="`Input of ${tool.name}`"><MarkedText :text="tool.input" :search="search" /></pre>
      <template v-if="!isAnswer">
        <h4>Output</h4>
        <pre v-if="tool.output" tabindex="0" :aria-label="`Output of ${tool.name}`"><MarkedText :text="tool.output" :search="search" /></pre>
        <p v-else class="muted">{{ tool.output === '' ? 'Empty.' : isWorking ? 'Still at work.' : 'The run stopped before the answer.' }}</p>
      </template>
    </details>
    <p v-if="message.decision?.url"><a :href="message.decision.url" target="_blank" rel="noopener">See it on GitHub<span class="sr">, in a new tab</span></a></p>
    <p v-if="spent" class="muted">{{ spent }}</p>
  </article>
</template>
