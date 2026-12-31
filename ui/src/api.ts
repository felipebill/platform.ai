import { onScopeDispose, readonly, ref, shallowRef } from 'vue'
import type { components } from './api-types'

export type Run = components['schemas']['Run']
export type RunState = Run['state']
export type RunList = components['schemas']['RunList']
export type RunDetails = components['schemas']['RunDetails']
export type Attempt = components['schemas']['RunAttempt']
export type Step = components['schemas']['Step']
export type StepDetails = components['schemas']['StepDetails']
export type Plan = components['schemas']['PlanToAnswer']
export type Answer = components['schemas']['Answer']
export type NewAnswer = components['schemas']['NewAnswer']
export type Conversation = components['schemas']['Conversation']
export type RunMessage = components['schemas']['RunMessage']
export type Stop = components['schemas']['Stop']
export type Continued = components['schemas']['Continued']
export type AgentFile = components['schemas']['DefinitionFile']
export type Limit = components['schemas']['Limit']
export type AgentResults = components['schemas']['AgentResults']
export type AgentRun = components['schemas']['AgentRun']
export type Write = components['schemas']['ShownWrite']
export type WriteState = Write['state']
export type WriteList = components['schemas']['WriteList']
export type AgentForm = components['schemas']['AgentForm']
export type AgentChange = components['schemas']['AgentChange']
export type AgentOptions = components['schemas']['AgentOptions']
export type OpenedPullRequest = components['schemas']['OpenedPullRequest']
export type PauseState = components['schemas']['PauseState']
export type Queue = components['schemas']['Queue']
export type QueuedTask = components['schemas']['QueuedTask']
export type RunPipeline = components['schemas']['RunPipeline']

/** While something works, and while nothing does. */
export const BUSY_MS = 2_000
export const CALM_MS = 10_000
const TIMEOUT_MS = 10_000

/** The answer to a plan that counts, which can be an older one. */
export const sendAnswer = (runId: string, answer: NewAnswer) =>
  send<Answer>(`/api/runs/${encodeURIComponent(runId)}/answer`, answer)

/** `stop` is the code of the stop that the person saw, so that a later one needs another click. */
export const continueRun = (runId: string, stop: string) =>
  send<Continued>(`/api/runs/${encodeURIComponent(runId)}/continue`, { stop })

/** All the agents, and not only one run. */
export const setPause = (paused: boolean) => send<PauseState>('/api/pause', { paused })

/** The agent as it is on GitHub, which can be newer than the one of this machine. */
export const readAgent = (name: string) => read<AgentForm>(`/api/agents/${encodeURIComponent(name)}/form`, SLOW())
export const readAgentOptions = () => read<AgentOptions>('/api/agent-options')
export const checkAgent = (form: AgentForm) => send<AgentChange>('/api/agents/check', form)
export const changeAgent = (form: AgentForm) => send<OpenedPullRequest>('/api/agents', form)

/** What waits for another service, such as the queue or GitHub. */
const SLOW = () => ({ signal: AbortSignal.timeout(3 * TIMEOUT_MS) })

const send = <T>(path: string, body: unknown) =>
  read<T>(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    ...SLOW(),
  })

export function readMessages(runId: string, query: { after?: number; before?: number; search?: string }) {
  const sent = new URLSearchParams()
  for (const [name, value] of Object.entries(query)) if (value) sent.set(name, String(value))
  return read<Conversation>(`/api/runs/${encodeURIComponent(runId)}/messages?${sent}`)
}

async function read<T>(path: string, options: RequestInit = {}): Promise<T> {
  const answer = await fetch(path, { signal: AbortSignal.timeout(TIMEOUT_MS), ...options })
  if (!answer.ok) {
    const { detail } = await answer.json().catch(() => ({ detail: null }))
    throw new Error(typeof detail === 'string' ? detail : `the answer was ${answer.status}`)
  }
  return answer.json()
}

/**
 * Asks again and again while the page is visible. After an error it keeps the last answer,
 * because what was true a moment ago is better than nothing. `pause` says how long to wait after
 * an answer. Without a time, it stops until somebody calls `ask`, which is also how a path that
 * changed is read.
 */
export function usePolling<T>(path: string | (() => string), pause: (answer: T) => number | null) {
  const answer = shallowRef<T | null>(null)
  const problem = ref('')
  const updatedAt = ref<Date | null>(null)
  let timer: ReturnType<typeof setTimeout> | undefined
  let isAsking = false
  let isOver = false
  let isDone = false
  // Somebody asked while an older answer was on its way.
  let isLate = false

  async function ask() {
    if (isAsking) isLate = true
    if (isAsking || isOver) return
    isAsking = true
    clearTimeout(timer)
    try {
      const found = await read<T>(typeof path === 'string' ? path : path())
      answer.value = found
      updatedAt.value = new Date()
      problem.value = ''
    } catch (error) {
      // The browser only says "Failed to fetch" when nobody answers.
      problem.value = error instanceof TypeError ? 'nobody answers' : (error as Error).message
    }
    isAsking = false
    if (isLate) {
      isLate = false
      return ask()
    }
    const wait = answer.value ? pause(answer.value) : BUSY_MS
    isDone = wait === null
    if (wait === null || isOver || document.hidden) return
    timer = setTimeout(ask, wait)
  }

  function onVisibility() {
    if (document.hidden) clearTimeout(timer)
    else if (!isDone) void ask()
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
