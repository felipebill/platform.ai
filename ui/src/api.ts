import { onScopeDispose, readonly, ref, shallowRef } from 'vue'
import type { components } from './api-types'

export type Run = components['schemas']['Run']
export type RunState = Run['state']
export type RunList = components['schemas']['RunList']
export type RunDetails = components['schemas']['RunDetails']
export type Step = components['schemas']['Step']
export type Graph = components['schemas']['Graph']

/** While something works, and while nothing does. */
export const BUSY_MS = 2_000
export const CALM_MS = 10_000
const TIMEOUT_MS = 10_000

async function read<T>(path: string): Promise<T> {
  const answer = await fetch(path, { signal: AbortSignal.timeout(TIMEOUT_MS) })
  if (!answer.ok) {
    const { detail } = await answer.json().catch(() => ({ detail: null }))
    throw new Error(typeof detail === 'string' ? detail : `the answer was ${answer.status}`)
  }
  return answer.json()
}

/**
 * Asks again and again while the page is visible. After an error it keeps the last answer,
 * because what was true a moment ago is better than nothing. `pause` says how long to wait after
 * an answer, and without a time it is the last one.
 */
export function usePolling<T>(path: string, pause: (answer: T) => number | null) {
  const answer = shallowRef<T | null>(null)
  const problem = ref('')
  const updatedAt = ref<Date | null>(null)
  let timer: ReturnType<typeof setTimeout> | undefined
  let isAsking = false
  let isOver = false

  async function ask() {
    if (isAsking || isOver) return
    isAsking = true
    clearTimeout(timer)
    try {
      const found = await read<T>(path)
      answer.value = found
      updatedAt.value = new Date()
      problem.value = ''
    } catch (error) {
      // The browser only says "Failed to fetch" when nobody answers.
      problem.value = error instanceof TypeError ? 'nobody answers' : (error as Error).message
    }
    isAsking = false
    const wait = answer.value ? pause(answer.value) : BUSY_MS
    if (wait === null) isOver = true
    if (wait === null || isOver || document.hidden) return
    timer = setTimeout(ask, wait)
  }

  function onVisibility() {
    if (document.hidden) clearTimeout(timer)
    else void ask()
  }

  document.addEventListener('visibilitychange', onVisibility)
  onScopeDispose(() => {
    isOver = true
    clearTimeout(timer)
    document.removeEventListener('visibilitychange', onVisibility)
  })
  void ask()
  return { answer, problem: readonly(problem), updatedAt: readonly(updatedAt), ask }
}
