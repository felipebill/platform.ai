import { computed, onScopeDispose, readonly, ref, shallowRef } from 'vue'
import { type Conversation, type RunMessage, readMessages } from './api'

/** The largest number that the API accepts. */
const END = 2 ** 31 - 1

export interface Start {
  search: string
  /** The number of the first message. `end` starts with the last ones. */
  from?: number | 'end'
}

/** The part of a conversation that is on the page. It grows at both ends. */
export function useConversation(runId: string) {
  const messages = shallowRef<RunMessage[]>([])
  const last = shallowRef<Conversation | null>(null)
  const hasEarlier = ref(false)
  const hasLater = ref(false)
  const problem = ref('')
  const isAsking = ref(false)
  let search = ''
  // An answer to an older question does not count.
  let newest = 0
  let again = () => Promise.resolve()

  async function load(query: { after?: number; before?: number }, take: (found: Conversation) => void) {
    const mine = ++newest
    again = () => load(query, take)
    isAsking.value = true
    try {
      const found = await readMessages(runId, { ...query, search })
      if (mine !== newest) return
      take(found)
      last.value = found
      problem.value = ''
    } catch (error) {
      if (mine !== newest) return
      problem.value = error instanceof TypeError ? 'nobody answers' : (error as Error).message
    }
    isAsking.value = false
  }

  function add(found: readonly RunMessage[]) {
    const all = new Map([...messages.value, ...found].map((message) => [message.number, message]))
    messages.value = [...all.values()].sort((a, b) => a.number - b.number)
  }
  const addLater = (found: Conversation) => {
    add(found.messages)
    hasLater.value = found.has_later
  }

  function start({ search: wanted, from = 1 }: Start) {
    search = wanted
    return load(from === 'end' ? { before: END } : { after: from - 1 }, (found) => {
      messages.value = found.messages
      hasEarlier.value = found.has_earlier
      hasLater.value = found.has_later
    })
  }
  const showEarlier = () =>
    load({ before: messages.value[0]!.number }, (found) => {
      add(found.messages)
      hasEarlier.value = found.has_earlier
    })
  const showLater = () => load({ after: messages.value.at(-1)!.number }, addLater)
  /** What happened since the last answer, also the result of a tool that was still at work. */
  async function follow() {
    if (isAsking.value || hasLater.value || !last.value) return
    const working = messages.value.find(({ kind, tools }) => kind === 'tool_call' && tools[0]?.output === null)
    await load({ after: working ? working.number - 1 : (messages.value.at(-1)?.number ?? 0) }, addLater)
  }

  onScopeDispose(() => newest++)
  return {
    messages: computed(() => messages.value),
    last: computed(() => last.value),
    hasEarlier: readonly(hasEarlier),
    hasLater: readonly(hasLater),
    problem: readonly(problem),
    isAsking: readonly(isAsking),
    start,
    showEarlier,
    showLater,
    follow,
    retry: () => again(),
  }
}

/** The messages one after the other in the same step. */
export function byStep(messages: readonly RunMessage[]): { step: string; messages: RunMessage[] }[] {
  const groups: { step: string; messages: RunMessage[] }[] = []
  for (const message of messages) {
    const group = groups.at(-1)
    if (group?.step === message.step) group.messages.push(message)
    else groups.push({ step: message.step, messages: [message] })
  }
  return groups
}

export function author({ kind, role, agent, decision }: RunMessage): string {
  if (kind === 'tool_call') return `${agent} used a tool`
  if (kind === 'error') return 'Error'
  if (decision) return `${decision.author} ${decision.approved ? 'approved' : 'rejected'} the ${decision.of} on ${decision.place}`
  return { system: `Instructions of ${agent}`, user: `Task for ${agent}` }[role] ?? agent
}

/** What a tool worked on, to know it without opening. Most tools of files have a path. */
export function target(input: string): string {
  let found: Record<string, unknown>
  try {
    found = Object(JSON.parse(input))
  } catch {
    // A secret that was hidden can leave a text that is no longer JSON.
    return ''
  }
  const value = found.path ?? Object.values(found).find((one) => typeof one === 'string')
  return typeof value === 'string' ? (value.split('\n')[0] ?? '') : ''
}

/** An answer with fields is JSON, in one long line. Empty when the text is not that. */
export function fields(text: string): string {
  if (!text.startsWith('{')) return ''
  try {
    return JSON.stringify(JSON.parse(text), null, 2)
  } catch {
    return ''
  }
}

/** The text in pieces, where each second one is what the person searched. */
export function mark(text: string, search: string): string[] {
  const wanted = search.trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return wanted ? text.split(new RegExp(`(${wanted})`, 'gi')) : [text]
}
export const has = (text: string, search: string) => mark(text, search).length > 1
