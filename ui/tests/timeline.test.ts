import { expect, test } from 'vitest'
import type { RunPipeline } from '../src/api'
import { shortName, tell, type Timeline, visitName } from '../src/timeline'
import { PIPELINE, makeStep } from './make'

const told = (...names: string[]) => tell(names.map((name) => makeStep(name)), PIPELINE)
const TEAM: RunPipeline = {
  ...PIPELINE,
  steps: [
    { name: 'read', kind: 'code', called_by: null },
    { name: 'build', kind: 'model', called_by: null },
    { name: 'build/coder', kind: 'model', called_by: 'build' },
    { name: 'build/docs', kind: 'model', called_by: 'build' },
    { name: 'check', kind: 'code', called_by: 'build' },
    { name: 'review', kind: 'model', called_by: null },
    { name: 'publish', kind: 'code', called_by: null },
  ],
}
const toldTeam = (...names: string[]) => tell(names.map((name) => ({ ...makeStep(name), seconds: 10, cost: 0.01 })), TEAM)
const rounds = (...names: string[]) => named(names, told(...names))
const named = (names: string[], { rounds }: Timeline) =>
  rounds.map(({ from, length, number, after }) => [
    names.slice(from, from + length).join(' '),
    number,
    after,
  ])

test('a run without corrections has no rounds', () => {
  expect(rounds('read', 'code', 'check', 'publish')).toEqual([])
  expect(rounds()).toEqual([])
})

test('a round starts where the work comes back, and the end of the run is not in it', () => {
  expect(rounds('read', 'code', 'check', 'review', 'code', 'check', 'review', 'publish')).toEqual([
    ['code check review', 1, null],
    ['code check review', 2, 'review'],
  ])
})

test('a step can send the work back before the next ones', () => {
  expect(rounds('code', 'check', 'code', 'check', 'review', 'code', 'check', 'review', 'publish')).toEqual([
    ['code check', 1, null],
    ['code check review', 2, 'check'],
    ['code check review', 3, 'review'],
  ])
})

test('the calls of a team are not rounds, and what a gate sends back is', () => {
  const call = (name: string) => [`build/${name}`, 'check', 'build']
  const team = ['build', ...call('coder'), ...call('coder'), 'review']
  const teamRounds = (...names: string[]) => named(names, toldTeam(...names))
  expect(teamRounds('read', ...team, 'publish')).toEqual([])
  expect(teamRounds('read', ...team, ...team, 'publish')).toEqual([
    [team.join(' '), 1, null],
    [team.join(' '), 2, 'review'],
  ])
  // After the last call, the supervisor is not asked again.
  const last = ['build', 'build/coder', 'check', 'build', 'build/docs', 'check', 'review']
  expect(teamRounds(...last, ...last)).toEqual([
    [last.join(' '), 1, null],
    [last.join(' '), 2, 'review'],
  ])
})

test('a team is below its supervisor, in order', () => {
  const { visits, teams } = toldTeam('read', 'build', 'build/coder', 'check', 'build', 'build/docs', 'check', 'build', 'review')
  // Each agent is below the choice that called it.
  expect(visits.map(({ column }) => column)).toEqual([1, 2, 2, 3, 4, 4, 5, 6, 7])
  expect(visits.map(({ calledBy }) => !!calledBy)).toEqual([false, false, true, true, false, true, true, false, false])
  expect(visits.map(shortName)).toEqual(['read', 'build', 'coder', 'check', 'build', 'docs', 'check', 'build', 'review'])
  expect(teams).toEqual([{ supervisor: 'build', from: 1, length: 7, calls: 2, depth: 0, seconds: 70, cost: expect.closeTo(0.07) }])
})

test('each time that the work comes to a team has its own box', () => {
  const { teams } = toldTeam('build', 'build/coder', 'check', 'review', 'build', 'review', 'build', 'build/docs')
  expect(teams.map(({ from, length, calls }) => [from, length, calls])).toEqual([
    [0, 3, 1],
    [4, 1, 0],
    [6, 2, 1],
  ])
})

test('a team inside another one is below its supervisor, with the guardrails that came after its agents', () => {
  const [lead, coder] = ['build/lead', 'build/lead/coder']
  const pipeline: RunPipeline = {
    ...TEAM,
    steps: [...TEAM.steps, { name: lead, kind: 'model', called_by: 'build' }, { name: coder, kind: 'model', called_by: lead }],
  }
  const names = ['build', lead, coder, 'check', lead, coder, 'check', 'build', 'build/docs', 'check', 'build', 'review']
  const { visits, teams, rounds } = tell(names.map((step) => makeStep(step)), pipeline)
  expect(visits.map(({ depth }) => depth)).toEqual([0, 1, 2, 2, 1, 2, 2, 0, 1, 1, 0, 0])
  expect(visits.map(({ column }) => column)).toEqual([1, 1, 1, 2, 3, 3, 4, 5, 5, 6, 7, 8])
  expect(visits.map(shortName).slice(1, 4)).toEqual(['lead', 'coder', 'check'])
  expect(teams.map(({ supervisor, depth, from, length, calls }) => [supervisor, depth, from, length, calls])).toEqual([
    ['build', 0, 0, 11, 2],
    [lead, 1, 1, 6, 2],
  ])
  expect(rounds).toEqual([])
})

test('without a team, each step has its own column', () => {
  const { visits, teams } = told('read', 'code', 'check', 'code')
  expect(visits.map(({ column }) => column)).toEqual([1, 2, 3, 4])
  expect(teams).toEqual([])
})

test('the plan and the code have their own rounds', () => {
  const plan = ['plan', 'ask', 'approve']
  const code = ['code', 'check', 'review']
  expect(rounds('read', ...plan, ...plan, ...code, 'code', 'publish')).toEqual([
    ['plan ask approve', 1, null],
    ['plan ask approve', 2, 'approve'],
    ['code', 1, null],
    ['code', 2, 'review'],
  ])
})

test('each visit has its type and its round', () => {
  const { visits } = told('read', 'code', 'check', 'code', 'old')
  expect(visits.map(visitName)).toEqual(['read', 'code, round 1', 'check', 'code, round 2', 'old'])
  expect(visits.map(({ kind }) => kind)).toEqual(['code', 'model', 'code', 'model', ''])
})
