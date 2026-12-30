import type { Attempt, Graph, Run, RunList, Step, StepDetails } from '../src/api'

export const makeRun = (changes: Partial<Run> = {}): Run => ({
  id: '12-1f3a9c07',
  repository: 'someone/project',
  issue: 12,
  title: 'Add a health check',
  agent: 'coder',
  state: 'finished',
  reason: '',
  retry: null,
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

export const makeAttempt = (number: number, changes: Partial<Attempt> = {}): Attempt => ({
  id: `0199-${number}`,
  number,
  kind: 'worker',
  worker: '3f2a9b1c0d2e',
  commit: '0123456789abcdef0123456789abcdef01234567',
  has_changes: false,
  platform: '0.8.0',
  state: 'finished',
  reason: '',
  started_at: new Date().toISOString(),
  ended_at: new Date().toISOString(),
  calls: 3,
  cost: 0.1234,
  ...changes,
})

export const makeStep = (step: string, state: Step['state'] = 'done'): Step => ({
  step,
  state,
  attempts: 1,
  seconds: 1,
  error: '',
  started_at: new Date().toISOString(),
  ended_at: null,
  agent: null,
  version: null,
  calls: 0,
  tokens: 0,
  input_tokens: null,
  output_tokens: null,
  cached_tokens: null,
  cost: 0,
})

export const makeDetails = (changes: Partial<StepDetails> = {}): StepDetails => ({
  input: [],
  output: [],
  files: [],
  changes: [],
  first_message: null,
  ...changes,
})

/** Smaller than the real one, and with each type of arrow. */
export const GRAPH: Graph = {
  steps: [
    { name: 'read', kind: 'code' },
    { name: 'approve', kind: 'person' },
    { name: 'code', kind: 'model' },
    { name: 'check', kind: 'code' },
    { name: 'publish', kind: 'code' },
  ],
  edges: [
    { source: null, target: 'read', label: '' },
    { source: 'read', target: 'approve', label: 'plan first' },
    { source: 'read', target: 'code', label: 'no plan' },
    { source: 'approve', target: 'code', label: 'approved' },
    { source: 'code', target: 'check', label: '' },
    { source: 'check', target: 'code', label: 'problems' },
    { source: 'check', target: null, label: 'dry run' },
    { source: 'check', target: 'publish', label: 'ready' },
    { source: 'publish', target: null, label: '' },
  ],
}
