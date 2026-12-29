import { expect, test } from 'vitest'
import type { Run } from '../src/api'
import { duration, issueUrl, money, needsYou, when } from '../src/runs'
import { makeRun } from './make'

const NOW = new Date(2026, 11, 28, 22, 30)
const ago = (days: number) => new Date(NOW.getTime() - days * 24 * 60 * 60 * 1000).toISOString()
const ids = (...runs: Partial<Run>[]) => needsYou(runs.map(makeRun), NOW).map((run) => run.id)

test('a plan waits for you, however old it is', () => {
  expect(ids({ id: 'a', state: 'waiting for a person', started_at: ago(90) })).toEqual(['a'])
})

test('a failure needs you for a week', () => {
  expect(ids({ id: 'a', state: 'failed', started_at: ago(6) })).toEqual(['a'])
  expect(ids({ id: 'a', state: 'stopped', started_at: ago(6) })).toEqual(['a'])
  expect(ids({ id: 'a', state: 'failed', started_at: ago(8) })).toEqual([])
})

test('a failure is over when the same issue has a newer run', () => {
  const failed = { id: 'a', state: 'failed', started_at: ago(2) } as const
  expect(ids(failed, { id: 'b', state: 'finished', started_at: ago(1) })).toEqual([])
  expect(ids(failed, { id: 'b', state: 'finished', started_at: ago(3) })).toEqual(['a'])
  expect(ids(failed, { id: 'b', state: 'finished', started_at: ago(1), issue: 99 })).toEqual(['a'])
  expect(ids(failed, { id: 'b', state: 'finished', started_at: ago(1), repository: 'other/repo' })).toEqual(['a'])
})

test.each(['running', 'trying again', 'waiting', 'finished', 'cancelled'] as const)('a run that is %s does not need you', (state) => {
  expect(ids({ state, started_at: ago(0) })).toEqual([])
})

test('the time is short, and says when it was not recorded', () => {
  expect(duration({ seconds: 172.86, calls: 19 })).toBe('2 min 53 s')
  expect(duration({ seconds: 119.7, calls: 1 })).toBe('2 min 00 s')
  expect(duration({ seconds: 42.2, calls: 1 })).toBe('42 s')
  expect(duration({ seconds: 0.2, calls: 0 })).toBe('Under 1 s')
  expect(duration({ seconds: 0, calls: 8 })).toBe('Not recorded')
  expect(duration({ seconds: 0, calls: 0 })).toBe('Not started')
})

test('a date is relative only when it is near', () => {
  const at = (...parts: [number, number, number, number, number]) => when(new Date(...parts).toISOString(), NOW)
  expect(at(2026, 11, 28, 0, 5)).toBe('Today 00:05')
  expect(at(2026, 11, 27, 23, 59)).toBe('Yesterday 23:59')
  expect(at(2026, 11, 3, 9, 0)).toBe('3 Dec 09:00')
  expect(at(2025, 11, 3, 9, 0)).toBe('3 Dec 2025 09:00')
})

test('a cost has the same 4 digits as the comments on the issues', () => {
  expect(money(0.3977619)).toBe('US$ 0.3978')
})

test('a run without an issue has no link', () => {
  expect(issueUrl(makeRun({ issue: null }))).toBeUndefined()
})
