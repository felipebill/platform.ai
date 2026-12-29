import type { Run, RunList } from '../src/api'

export const makeRun = (changes: Partial<Run> = {}): Run => ({
  id: '12-1f3a9c07',
  repository: 'someone/project',
  issue: 12,
  title: 'Add a health check',
  agent: 'coder',
  state: 'finished',
  reason: '',
  step: null,
  dry_run: false,
  started_at: new Date().toISOString(),
  finished_at: null,
  seconds: 61,
  calls: 3,
  cost: 0.1234,
  pull_request: null,
  ...changes,
})

export function makeList(...runs: Partial<Run>[]): RunList {
  const made = runs.map(makeRun)
  const counts: Record<string, number> = {}
  for (const { state } of made) counts[state] = (counts[state] ?? 0) + 1
  return { runs: made, counts }
}
