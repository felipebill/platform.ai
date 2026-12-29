import type { Graph, RunDetails, Step } from './api'

export type StepStatus = Step['state'] | 'none'
export type Side = 'left' | 'right'

const KINDS: Record<string, string> = { model: 'Model', code: 'Our code', person: 'You' }
/** Who does the work of a step. A new type has at least its own name. */
export const kindName = (kind: string) => KINDS[kind] ?? kind

export interface Box {
  name: string
  kind: string
  status: StepStatus
  times: number
  isCurrent: boolean
}

/** An arrow that goes around the boxes. `from` and `to` are rows, and the end is the row after the last step. */
export interface Around {
  from: number
  to: number
  label: string
  side: Side
  lane: number
  wasTaken: boolean
}

/** An arrow to the next row, which starts in the row `from`. */
export interface Straight {
  from: number
  label: string
  wasTaken: boolean
}

export interface Drawing {
  boxes: Box[]
  straight: Straight[]
  around: Around[]
  lanes: Record<Side, number>
  /** Steps of the run that the graph does not have, because it changed after the run. */
  missing: string[]
}

/**
 * Where each thing goes, for any graph: one row for each step, in the order of the API. An arrow that
 * skips steps goes around by the left. One that goes back, or that ends the run early, by the right.
 */
export function draw(graph: Graph, { run, steps }: RunDetails): Drawing {
  const end = graph.steps.length
  const rows = new Map(graph.steps.map(({ name }, row) => [name, row]))
  const rowOf = (name: string) => rows.get(name) ?? -1
  const last = steps.at(-1)

  const taken = new Set<string>()
  steps.forEach((step, n) => {
    const next = steps[n + 1]
    if (next) taken.add(`${rowOf(step.step)}>${rowOf(next.step)}`)
    else if (run.state === 'finished') taken.add(`${rowOf(step.step)}>${end}`)
  })

  const straight: Straight[] = []
  const around: Around[] = []
  for (const { source, target, label } of graph.edges) {
    // The start is always the arrow to the first step, so it says nothing.
    if (source === null) continue
    const from = rowOf(source)
    const to = target === null ? end : rowOf(target)
    const wasTaken = taken.has(`${from}>${to}`)
    if (to === from + 1) straight.push({ from, label, wasTaken })
    else around.push({ from, to, label, side: to <= from || to === end ? 'right' : 'left', lane: 0, wasTaken })
  }
  const lanes = { left: setLanes(around, 'left'), right: setLanes(around, 'right') }

  const isOver = run.state === 'finished' || run.state === 'cancelled'
  const boxes = graph.steps.map(({ name, kind }) => {
    const visits = steps.filter(({ step }) => step === name)
    return {
      name,
      kind,
      status: visits.at(-1)?.state ?? ('none' as const),
      times: visits.length,
      isCurrent: !isOver && last?.step === name,
    }
  })
  const missing = [...new Set(steps.map(({ step }) => step))].filter((name) => !rows.has(name))
  return { boxes, straight, around, lanes, missing }
}

/** Arrows with the same target share a lane. The others get their own where they would cross. */
function setLanes(around: Around[], side: Side): number {
  const groups = new Map<number, Around[]>()
  for (const arrow of around.filter((one) => one.side === side))
    groups.set(arrow.to, [...(groups.get(arrow.to) ?? []), arrow])
  const spans = [...groups.values()].map((arrows) => {
    const all = arrows.flatMap(({ from, to }) => [from, to])
    return { arrows, top: Math.min(...all), bottom: Math.max(...all) }
  })
  // The short ones stay close to the boxes.
  spans.sort((a, b) => a.bottom - a.top - (b.bottom - b.top) || a.top - b.top)
  const lanes: (typeof spans)[] = []
  for (const span of spans) {
    let lane = lanes.findIndex((others) => others.every((one) => span.top >= one.bottom || span.bottom <= one.top))
    if (lane < 0) lane = lanes.push([]) - 1
    lanes[lane]!.push(span)
    for (const arrow of span.arrows) arrow.lane = lane
  }
  return lanes.length
}
