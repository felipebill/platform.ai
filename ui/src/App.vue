<script setup lang="ts">
import { nextTick, useTemplateRef } from 'vue'
import { RouterLink, RouterView, useRouter } from 'vue-router'
import PauseBar from './components/PauseBar.vue'

// The port of gateway/docker-compose.yml.
const LITELLM = 'http://127.0.0.1:4000/ui'

const main = useTemplateRef<HTMLElement>('main')
useRouter().afterEach(async (to, from) => {
  // A screen reader starts at the new page. A filter of the same page changes only the query.
  if (!from.matched.length || to.path === from.path) return
  await nextTick()
  main.value?.focus()
})
</script>

<template>
  <a class="skip" href="#main">Skip to the content</a>
  <nav class="rail" aria-label="Pages">
    <RouterLink class="brand" to="/" aria-label="platform.ai, first page">platform.ai</RouterLink>
    <RouterLink to="/" :class="{ inside: $route.path.startsWith('/runs/') }">Runs</RouterLink>
    <RouterLink to="/queue">Queue</RouterLink>
    <RouterLink to="/approvals">Approvals</RouterLink>
    <RouterLink to="/agents" :class="{ inside: $route.path.startsWith('/agents/') }">Agents</RouterLink>
    <RouterLink to="/writes">Writes</RouterLink>
    <a :href="LITELLM" target="_blank" rel="noopener">Keys and budgets<span class="sr"> in LiteLLM, in a new tab</span></a>
  </nav>
  <PauseBar />
  <main id="main" ref="main" tabindex="-1">
    <RouterView v-slot="{ Component, route }">
      <component :is="Component" :key="route.path" />
    </RouterView>
  </main>
</template>
