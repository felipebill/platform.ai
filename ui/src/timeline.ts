import type { RunPipeline, Step } from './api'

const KINDS: Record<string, string> = { model: 'Model', code: 'Our code', person: 'You' }
/** Who does the work of a step. A new type has at least its own name. */
export const kindName = (kind: string) => KINDS[kind] ?? kind

/** One time that a step ran. */
export interface Visit {
  step: Step
  /** Empty in a step that the pipeline of the run does not have. */
  kind: string
  round: number | null
}

/** Steps that ran again because a later one sent the work back. `from` is a position in the visits. */
export interface Round {
  from: number
  length: number
  number: number
  /** The step that sent the work back. */
  after: string | null
}

export interface Timeline {
  visits: Visit[]
  rounds: Round[]
}

/**
 * The steps after a supervisor while its team works: each agent, its check, and the supervisor again.
 * They repeat because the work goes on, and not because somebody sent it back.
 */
function insideTeams(names: readonly string[]): boolean[] {
  const inside = names.map(() => false)
  let n = 0
  while (n < names.length) {
    const supervisor = names[n]!
    let next = n + 1
    while (names[next]?.startsWith(`${supervisor}/`)) next += names[next + 2] === supervisor ? 3 : 2
    inside.fill(true, n + 1, next)
    n = next
  }
  return inside
}

/** What ran, in order. It only looks at the names, so it works for any pipeline. */
export function tell(steps: readonly Step[], pipeline: RunPipeline): Timeline {
  const kinds = new Map(pipeline.steps.map(({ name, kind }) => [name, kind]))
  const names = steps.map(({ step }) => step)
  const isInside = insideTeams(names)

  // A round starts at the step where the work comes back, also in the first time that it ran.
  const heads = new Set<string>()
  let seen = new Set<string>()
  for (const [n, name] of names.entries()) {
    if (isInside[n]) continue
    if (seen.has(name)) {
      heads.add(name)
      seen = new Set()
    }
    seen.add(name)
  }
  const starts = names.flatMap((name, n) => (heads.has(name) && !isInside[n] ? [n] : []))
  const isRepeated = (name: string) => names.indexOf(name) !== names.lastIndexOf(name)
  const rounds = starts.map((from, n) => {
    // What comes after the last repeated step, such as the end of the run, is not a part of it.
    const own = names.slice(from, starts[n + 1])
    const number = starts.slice(0, n + 1).filter((start) => names[start] === names[from]).length
    return {
      from,
      length: own.findLastIndex(isRepeated) + 1,
      number,
      after: number > 1 ? (names[from - 1] ?? null) : null,
    }
  })
  const visits = steps.map((step, n) => ({
    step,
    kind: kinds.get(step.step) ?? '',
    round: rounds.find(({ from, length }) => n >= from && n < from + length)?.number ?? null,
  }))
  return { visits, rounds }
}

export const visitName = ({ step, round }: Visit) => (round === null ? step.step : `${step.step}, round ${round}`)
