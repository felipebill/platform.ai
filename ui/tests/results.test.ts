import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { AgentResults, AgentRun } from '../src/api'
import App from '../src/App.vue'
import { summarize } from '../src/results'
import { routes } from '../src/router'

const fetched = vi.fn<(path: string) => Promise<Response>>()
let page: VueWrapper

const makeRun = (changes: Partial<AgentRun> = {}): AgentRun => ({
  id: '12-1f3a9c07',
  started_at: new Date().toISOString(),
  state: 'finished',
  issue: 12,
  title: 'Add a health check',
  cost: 0.5,
  repository: 'me/app',
  pull_request: 50,
  pull_request_state: 'merged',
  reviews: 2,
  ...changes,
})

async function open(results: Partial<AgentResults>, query = '') {
  const answer = { agent: 'coder', current: 'new', versions: [], ...results }
  fetched.mockImplementation(async () => Response.json(answer))
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push(`/agents/coder/results${query}`)
  page = mount(App, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
  return router
}
const sides = () => page.findAll('.results').map((side) => side.attributes('aria-label'))

beforeEach(() => vi.stubGlobal('fetch', fetched))
afterEach(() => {
  page?.unmount()
  fetched.mockReset()
  vi.unstubAllGlobals()
})

test('an average counts only the runs that have the number', () => {
  const summary = summarize([
    makeRun({ cost: 0.25, reviews: 1 }),
    // It continued the same pull request.
    makeRun({ cost: 0.75, reviews: null }),
    makeRun({ cost: null, state: 'failed', pull_request: null, pull_request_state: null, reviews: null }),
    makeRun({ cost: null, pull_request: 51, pull_request_state: 'closed', reviews: 2 }),
  ])
  expect(summary).toEqual({
    runs: 4, failed: 1, merged: 1, closed: 1, open: 0, unknown: 0,
    cost: { value: 0.5, of: 2 }, reviews: { value: 1.5, of: 2 },
  })
  expect(summarize([]).cost).toBeNull()
})

test('two versions are side by side, with their runs and the warning', async () => {
  await open({
    versions: [
      { version: 'new', runs: [makeRun()] },
      { version: 'old', runs: [makeRun({ id: '9-a', cost: 0.25 }), makeRun({ id: '8-a', cost: 0.75 })] },
    ],
  })
  expect(sides()).toEqual(['new (current)', 'old'])
  expect(page.text()).toContain('Each version worked on different issues')
  const [left, right] = page.findAll('.results').map((side) => side.text())
  expect(left).toContain('average of 1 run')
  expect(right).toContain('average of 2 runs')
  expect(right).toContain('of 2 runs')
  expect(page.get('tbody a[target]').attributes('href')).toBe('https://github.com/me/app/pull/50')
  // The bars of both sides have the same scale.
  expect(page.findAll('td i').map((bar) => bar.attributes('style'))).toEqual([
    expect.stringContaining('66.6'),
    expect.stringContaining('33.3'),
    'width: 100%;',
  ])
})

test('with more versions, the person chooses two and the address keeps them', async () => {
  const versions = ['c', 'b', null].map((version) => ({ version, runs: [makeRun()] }))
  const router = await open({ versions, current: 'd' }, '?right=not-recorded')
  expect(sides()).toEqual(['c', 'Version not recorded'])
  expect(page.text()).toContain('The current version, d, has no run yet.')
  await page.get('#version-left').setValue('b')
  await flushPromises()
  expect(sides()).toEqual(['b', 'Version not recorded'])
  expect(router.currentRoute.value.query).toEqual({ left: 'b', right: 'not-recorded' })
})

test('one version alone is shown, and an old run has no link', async () => {
  const old = makeRun({ id: '7-a', state: null, issue: null, title: '', pull_request: null, pull_request_state: null })
  await open({ versions: [{ version: 'new', runs: [old] }] })
  expect(sides()).toEqual(['new (current)'])
  expect(page.find('tbody a').exists()).toBe(false)
  expect(page.get('tbody').text()).toContain('Not recorded')
})

test('an agent without runs says so', async () => {
  await open({})
  expect(page.text()).toContain('This agent did not work in any run yet.')
})

test('a long list starts with the newest ones', async () => {
  const runs = Array.from({ length: 12 }, (_, n) => makeRun({ id: `${n}-a` }))
  await open({ versions: [{ version: 'new', runs }] })
  expect(page.findAll('tbody tr')).toHaveLength(10)
  await page.get('.results button').trigger('click')
  expect(page.findAll('tbody tr')).toHaveLength(12)
})
