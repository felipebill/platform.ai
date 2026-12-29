import type { AgentRun } from './api'

/** An average, and how many runs it has. */
export interface Average {
  value: number
  of: number
}

export interface Summary {
  runs: number
  failed: number
  // Pull requests, and not runs, because two runs can work on the same one.
  merged: number
  closed: number
  open: number
  unknown: number
  cost: Average | null
  reviews: Average | null
}

/** A failure that waits for a person. One that was continued and ended well does not count. */
export const hasFailed = ({ state }: AgentRun) => state === 'failed' || state === 'stopped'

function average(values: readonly (number | null)[]): Average | null {
  const known = values.filter((value) => value !== null)
  if (!known.length) return null
  return { value: known.reduce((sum, value) => sum + value, 0) / known.length, of: known.length }
}

export function summarize(runs: readonly AgentRun[]): Summary {
  const pulls = new Map<string, AgentRun['pull_request_state']>()
  for (const run of runs) if (run.pull_request) pulls.set(`${run.repository}#${run.pull_request}`, run.pull_request_state)
  const ended = (state: AgentRun['pull_request_state']) => [...pulls.values()].filter((one) => one === state).length
  return {
    runs: runs.length,
    failed: runs.filter(hasFailed).length,
    merged: ended('merged'),
    closed: ended('closed'),
    open: ended('open'),
    unknown: ended('unknown'),
    cost: average(runs.map((run) => run.cost)),
    reviews: average(runs.map((run) => run.reviews)),
  }
}

export const runsText = (amount: number) => `${amount} ${amount === 1 ? 'run' : 'runs'}`

export const PULL_REQUESTS = {
  merged: 'merged',
  closed: 'closed',
  open: 'open',
  unknown: 'not checked yet',
} as const
