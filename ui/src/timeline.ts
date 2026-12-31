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
  /** From 1. A supervisor is above each agent that it calls. */
  column: number
  /** The supervisor that called it. Then it is below that one, in the box of its team. */
  calledBy: string | null
  /** How many supervisors are above it. */
  depth: number
}

/** The work of a team, from when it came to the supervisor until it went on. */
export interface Team {
  supervisor: string
  /** 1 in a team inside another one. */
  depth: number
  /** Positions in the visits. */
  from: number
  length: number
  /** How many agents it called. */
  calls: number
  seconds: number
  /** With the teams inside it. */
  cost: number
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
  teams: Team[]
}

/** Who called each visit, from the one right above it. Empty on the line of the run. */
function findCallers(names: readonly string[], pipeline: RunPipeline): string[][] {
  const callers = new Map(pipeline.steps.map(({ name, called_by }) => [name, called_by]))
  const above = (name: string): string[] => {
    const caller = callers.get(name)
    return caller ? [caller, ...above(caller)] : []
  }
  const found: string[][] = []
  for (const [n, name] of names.entries()) {
    const own = above(name)
    // The teams share the guardrails, so they are in the team of the agent that worked before them.
    const isShared = own.length > 0 && !name.startsWith(`${own[0]}/`)
    found.push(isShared && found[n - 1]?.length ? found[n - 1]! : own)
  }
  return found
}

/** Each time that the work came to a supervisor, with all that its team did. A team comes before the ones inside it. */
function findTeams(steps: readonly Step[], callers: readonly string[][]): Team[] {
  const supervisors = new Set(callers.flat())
  const teams: Team[] = []
  for (const [from, { step: supervisor }] of steps.entries()) {
    const isOpen = teams.some((team) => team.supervisor === supervisor && from < team.from + team.length)
    if (!supervisors.has(supervisor) || isOpen) continue
    let n = from + 1
    // It comes back to choose again after its team worked. Two times in a row are two rounds.
    while (n < steps.length && (callers[n]!.includes(supervisor) || (steps[n]!.step === supervisor && steps[n - 1]!.step !== supervisor))) n++
    const own = steps.slice(from, n)
    teams.push({
      supervisor,
      depth: callers[from]!.length,
      from,
      length: own.length,
      calls: own.filter(({ step }, at) => at > 0 && own[at - 1]!.step === supervisor && step !== supervisor).length,
      seconds: own.reduce((sum, { seconds }) => sum + seconds, 0),
      cost: own.reduce((sum, { cost }) => sum + cost, 0),
    })
  }
  return teams
}

/** What ran, in order. It never looks for a known name, so it works for any pipeline. */
export function tell(steps: readonly Step[], pipeline: RunPipeline): Timeline {
  const kinds = new Map(pipeline.steps.map(({ name, kind }) => [name, kind]))
  const names = steps.map(({ step }) => step)
  const callers = findCallers(names, pipeline)
  const teams = findTeams(steps, callers)
  // The steps of a team repeat because the work goes on, and not because somebody sent it back.
  const isInside = names.map((_, n) => teams.some(({ from, length }) => n > from && n < from + length))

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
  let column = 0
  const visits = steps.map((step, n) => ({
    step,
    kind: kinds.get(step.step) ?? '',
    round: rounds.find(({ from, length }) => n >= from && n < from + length)?.number ?? null,
    column: n > 0 && callers[n]![0] === names[n - 1] ? column : ++column,
    calledBy: callers[n]![0] ?? null,
    depth: callers[n]!.length,
  }))
  return { visits, rounds, teams }
}

/** Without the name of the supervisor, which is on the box. */
export const shortName = ({ step, calledBy }: Visit) => step.step.replace(calledBy ? `${calledBy}/` : '', '')
export const visitName = ({ step, round }: Visit) => (round === null ? step.step : `${step.step}, round ${round}`)
