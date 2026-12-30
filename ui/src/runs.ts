import { BUSY_MS, CALM_MS, type Run, type RunState } from './api'

/** In the order in which a person wants to see them, which is the one of the API. */
export const STATES: Record<RunState, string> = {
  'waiting for a person': 'Waits for you',
  failed: 'Failed',
  stopped: 'Stopped',
  'trying again': 'Trying again',
  running: 'Running',
  waiting: 'In the queue',
  finished: 'Finished',
  cancelled: 'Cancelled',
}

export const isState = (value: unknown): value is RunState => typeof value === 'string' && Object.hasOwn(STATES, value)

const DAY_MS = 24 * 60 * 60 * 1000
const RECENT_MS = 7 * DAY_MS

/**
 * What a person has to look at. A failure stops being news after a week, or when the same
 * issue has a newer run. A plan waits until somebody answers.
 */
export function needsYou(runs: readonly Run[], now: Date): Run[] {
  const newest = new Map<string, string>()
  for (const run of runs) {
    const key = `${run.repository}#${run.issue}`
    if (run.started_at > (newest.get(key) ?? '')) newest.set(key, run.started_at)
  }
  return runs.filter((run) => {
    if (run.state === 'waiting for a person') return true
    if (run.state !== 'failed' && run.state !== 'stopped') return false
    const isNewest = newest.get(`${run.repository}#${run.issue}`) === run.started_at
    return isNewest && now.getTime() - Date.parse(run.started_at) < RECENT_MS
  })
}

/** It goes on without a person. */
export const goesOn = (run: Run) => ['running', 'trying again', 'waiting'].includes(run.state)
/** How long until the next question about these runs. */
export const pauseFor = (runs: readonly Run[]) => (runs.some(goesOn) ? BUSY_MS : CALM_MS)

const site = 'https://github.com'
export const issueUrl = (run: Pick<Run, 'issue' | 'repository'>) => (run.issue ? `${site}/${run.repository}/issues/${run.issue}` : undefined)
export const runPath = (run: Pick<Run, 'id'>) => `/runs/${encodeURIComponent(run.id)}`
export const conversationPath = (id: string, message?: number | null) => ({
  path: `/runs/${encodeURIComponent(id)}/conversation`,
  hash: message ? `#message-${message}` : '',
})
export const writesPath = (id: string) => ({ path: '/writes', query: { run: id } })
export const planPath = (run: Run) => ({ path: '/approvals', hash: `#run-${run.id}` })
export const pullRequestUrl = (run: Run) => `${site}/${run.repository}/pull/${run.pull_request}`

export const money = (amount: number) => `US$ ${amount.toFixed(4)}`

export const count = (amount: number) => amount.toLocaleString('en-GB')

/** How long the steps worked. The runs from before this was recorded have calls and no time. */
export function duration(run: Pick<Run, 'seconds' | 'calls'>): string {
  const seconds = Math.round(run.seconds)
  if (!run.seconds) return run.calls ? 'Not recorded' : 'Not started'
  if (seconds < 1) return 'Under 1 s'
  if (seconds < 60) return `${seconds} s`
  return `${Math.floor(seconds / 60)} min ${String(seconds % 60).padStart(2, '0')} s`
}

/** How long ago, for what goes on now. */
export function ago(text: string, now: Date): string {
  const minutes = Math.floor(Math.max(0, now.getTime() - Date.parse(text)) / 60_000)
  if (minutes < 1) return 'less than a minute'
  if (minutes < 60) return `${minutes} min`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} h ${String(minutes % 60).padStart(2, '0')} min`
  const days = Math.floor(hours / 24)
  return `${days} ${days === 1 ? 'day' : 'days'}`
}

/** What the worker does after an attempt that failed. */
export function nextAttempt({ at, attempt, max_attempts }: NonNullable<Run['retry']>): string {
  return `Attempt ${attempt} of ${max_attempts} starts by itself at ${new Date(at).toLocaleTimeString('en-GB')}.`
}

export function when(text: string, now: Date): string {
  const date = new Date(text)
  const time = date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })
  const midnight = (day: Date) => new Date(day.getFullYear(), day.getMonth(), day.getDate()).getTime()
  // Rounded, because a day has 23 or 25 hours when the clock changes.
  const days = Math.round((midnight(now) - midnight(date)) / DAY_MS)
  if (days === 0) return `Today ${time}`
  if (days === 1) return `Yesterday ${time}`
  const year = date.getFullYear() === now.getFullYear() ? undefined : 'numeric'
  return `${date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year })} ${time}`
}
