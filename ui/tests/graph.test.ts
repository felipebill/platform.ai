import { expect, test } from 'vitest'
import type { Graph, Run, Step } from '../src/api'
import { draw } from '../src/graph'
import { GRAPH, makeRun, makeStep } from './make'

const drawing = (steps: Step[], run: Partial<Run> = {}, graph: Graph = GRAPH) =>
  draw(graph, { run: makeRun(run), steps })
const taken = ({ straight, around }: ReturnType<typeof draw>) =>
  [...straight.map((arrow) => ({ ...arrow, to: arrow.from + 1 })), ...around]
    .filter((arrow) => arrow.wasTaken)
    .map(({ from, to }) => `${from}>${to}`)
    .sort()

test('a box says how its last time ended, and how many times it ran', () => {
  const steps = [makeStep('read'), makeStep('code'), makeStep('check', 'failed'), makeStep('code', 'running')]
  const { boxes } = drawing(steps, { state: 'running' })
  expect(boxes.map(({ name, status, times, isCurrent }) => [name, status, times, isCurrent])).toEqual([
    ['read', 'done', 1, false],
    ['approve', 'none', 0, false],
    ['code', 'running', 2, true],
    ['check', 'failed', 1, false],
    ['publish', 'none', 0, false],
  ])
})

test('the arrows of the run are the ones between its steps', () => {
  const back = ['read', 'code', 'check', 'code', 'check', 'publish'].map((name) => makeStep(name))
  expect(taken(drawing(back))).toEqual(['0>2', '2>3', '3>2', '3>4', '4>5'])
  // A run that has not finished did not reach the end.
  expect(taken(drawing([makeStep('read')], { state: 'failed' }))).toEqual([])
  expect(taken(drawing(['read', 'code', 'check'].map((name) => makeStep(name))))).toContain('3>5')
})

test('a finished run has no current step', () => {
  expect(drawing([makeStep('publish')]).boxes.some((box) => box.isCurrent)).toBe(false)
  expect(drawing([makeStep('publish', 'failed')], { state: 'failed' }).boxes.at(-1)?.isCurrent).toBe(true)
})

test('a new step of the graph has its box and arrows', () => {
  const graph: Graph = {
    steps: [...GRAPH.steps, { name: 'announce', kind: 'robot' }],
    edges: [...GRAPH.edges, { source: 'publish', target: 'announce', label: 'news' }],
  }
  const { boxes, straight, around } = drawing([makeStep('announce', 'running')], { state: 'running' }, graph)
  expect(boxes.at(-1)).toMatchObject({ name: 'announce', kind: 'robot', status: 'running' })
  expect(straight).toContainEqual({ from: 4, label: 'news', wasTaken: false })
  expect(around).toContainEqual(expect.objectContaining({ from: 4, to: 6, side: 'right' }))
})

test('arrows that would cross have different lanes, and the ones with one target share it', () => {
  const step = (name: string) => ({ name, kind: 'code' })
  const edge = (source: string, target: string | null) => ({ source, target, label: '' })
  const graph = {
    steps: ['a', 'b', 'c', 'd', 'e'].map(step),
    edges: [edge('a', 'd'), edge('b', 'd'), edge('c', 'e'), edge('d', 'a'), edge('b', null), edge('c', null)],
  }
  const { around, lanes } = drawing([], {}, graph)
  const lane = (from: number, to: number) => around.find((one) => one.from === from && one.to === to)?.lane
  expect(lanes).toEqual({ left: 2, right: 2 })
  expect(lane(0, 3)).toBe(lane(1, 3))
  expect(lane(2, 4)).not.toBe(lane(0, 3))
  expect(lane(1, 5)).toBe(lane(2, 5))
  expect(lane(3, 0)).not.toBe(lane(1, 5))
})

test('a step that the graph no longer has is not lost', () => {
  expect(drawing([makeStep('old'), makeStep('old'), makeStep('read')]).missing).toEqual(['old'])
})
