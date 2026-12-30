<script setup lang="ts">
import { RouterLink } from 'vue-router'
import { type AgentFile, CALM_MS, usePolling } from '../api'
import { describeLimit, editPath, fileUrl, hasNoLimits, resultsPath } from '../agents'
import ProblemNote from '../components/ProblemNote.vue'

const { answer: agents, problem, updatedAt, ask } = usePolling<AgentFile[]>('/api/agents', () => CALM_MS)
</script>

<template>
  <div class="heading">
    <h1>Agents</h1>
    <RouterLink class="btn primary" to="/agents/new">New agent</RouterLink>
  </div>
  <p class="muted">Read from the files in <code>agents/definitions</code>. A change goes through a pull request.</p>
  <ProblemNote v-if="problem" what="The agents" :problem="problem" :updated-at="updatedAt" @retry="ask" />
  <p v-if="!agents && !problem" class="muted">Loading the agents…</p>
  <p v-if="agents && !agents.length" class="empty">There is no definition of an agent.</p>
  <article v-for="{ name, definition, problem: reason } in agents" :key="name" class="panel agent" :aria-labelledby="`agent-${name}`">
    <header>
      <div>
        <h2 :id="`agent-${name}`">{{ name }}</h2>
        <p v-if="definition">{{ definition.description }}</p>
      </div>
      <RouterLink v-if="definition" class="btn" :to="editPath(name)">Edit<span class="sr"> {{ name }}</span></RouterLink>
      <RouterLink class="btn" :to="resultsPath(name)">See the results<span class="sr"> of {{ name }}</span></RouterLink>
      <a class="btn" :href="fileUrl(name)" target="_blank" rel="noopener">Open on GitHub<span class="sr">: {{ name }}, in a new tab</span></a>
    </header>
    <div v-if="!definition">
      <p><strong>This file is not valid, so the agent cannot run.</strong></p>
      <p class="error">{{ reason }}</p>
    </div>
    <template v-else>
      <dl class="facts">
        <div><dt>Model</dt><dd>{{ definition.model }}</dd></div>
        <div><dt>Version</dt><dd><code>{{ definition.version }}</code></dd></div>
        <div class="tools">
          <dt>Tools</dt>
          <dd v-if="!definition.tools.length">None</dd>
          <dd v-for="tool in definition.tools" :key="tool"><code>{{ tool }}</code></dd>
        </div>
      </dl>
      <div>
        <h3>Limits each time it works</h3>
        <p v-if="hasNoLimits(definition.limits)" class="muted">The file sets none, so these are the maximums of the platform.</p>
        <dl class="facts limits">
          <div v-for="limit in definition.limits" :key="limit.name">
            <dt>{{ describeLimit(limit).label }}</dt>
            <dd>{{ describeLimit(limit).value }}<small v-if="!limit.is_own && !hasNoLimits(definition.limits)" class="muted">platform maximum</small></dd>
          </div>
        </dl>
      </div>
      <details>
        <summary>Prompt<span class="sr"> of {{ name }}</span></summary>
        <pre tabindex="0" :aria-label="`Prompt of ${name}`">{{ definition.prompt }}</pre>
      </details>
    </template>
  </article>
</template>
