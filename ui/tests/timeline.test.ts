import { expect, test } from 'vitest'
import { tell, visitName } from '../src/timeline'
import { PIPELINE, makeStep } from './make'

const told = (...names: string[]) => tell(names.map((name) => makeStep(name)), PIPELINE)
const rounds = (...names: string[]) =>
  told(...names).rounds.map(({ from, length, number, after }) => [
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
  expect(rounds('read', ...team, 'publish')).toEqual([])
  expect(rounds('read', ...team, ...team, 'publish')).toEqual([
    [team.join(' '), 1, null],
    [team.join(' '), 2, 'review'],
  ])
  // After the last call, the supervisor is not asked again.
  const last = ['build', 'build/coder', 'check', 'build', 'build/docs', 'check', 'review']
  expect(rounds(...last, ...last)).toEqual([
    [last.join(' '), 1, null],
    [last.join(' '), 2, 'review'],
  ])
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
