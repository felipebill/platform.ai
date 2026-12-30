import type { Limit } from './api'
import { count } from './runs'

const FOLDER = 'https://github.com/felipebill/platform.ai/blob/main/agents/definitions'
export const fileUrl = (name: string) => `${FOLDER}/${encodeURIComponent(name)}.yaml`
export const editPath = (name: string) => `/agents/${encodeURIComponent(name)}/edit`
export const resultsPath = (name: string) => `/agents/${encodeURIComponent(name)}/results`

export const LABELS: Record<string, string> = {
  max_attempts: 'Attempts',
  max_model_calls: 'Calls to the model',
  max_tool_calls: 'Calls to tools',
  max_cost: 'Cost',
  max_output_tokens: 'Output tokens per call',
  max_changes: 'Changed files',
  max_file_bytes: 'Size of each file',
  max_total_bytes: 'Size of all the changes',
  max_read_bytes: 'Size of what it reads',
}

/** A limit that is new in the API appears with the name that it has in the file. */
export function describeLimit({ name, value }: Limit) {
  const label = LABELS[name] ?? name
  if (name === 'max_cost') return { label, value: `US$ ${value.toFixed(2)}` }
  if (name.endsWith('_bytes')) return { label, value: `${count(value / 1000)} kB` }
  return { label, value: count(value) }
}

export const hasNoLimits = (limits: readonly Limit[]) => !limits.some((limit) => limit.is_own)
