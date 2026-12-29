import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Run, Step } from '../src/api'
import App from '../src/App.vue'
import { routes } from '../src/router'
import { GRAPH, makeRun, makeStep } from './make'

const fetched = vi.fn<(path: string) => Promise<Response>>()
let page: VueWrapper

const answer = (steps: Step[], run: Partial<Run> = {}, graph = GRAPH) =>
  fetched.mockImplementation(async (path) =>
    Response.json(path === '/api/graph' ? graph : { run: makeRun(run), steps }),
  )

async function open(path = '/runs/12-1f3a9c07') {
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push(path)
  page = mount(App, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
}
const box = (name: string) => page.findAll('.step').find((one) => one.get('strong').text().startsWith(name))!

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', fetched)
})
afterEach(() => {
  page.unmount()
  fetched.mockReset()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

test('the page has the facts of the run and its graph', async () => {
  answer(['read', 'code', 'check', 'publish'].map((name) => makeStep(name)), { pull_request: 145 })
  await open()
  expect(page.get('h1').text()).toBe('Add a health check')
  expect(document.title).toBe('Add a health check, platform.ai')
  for (const text of ['Finished', 'Issue #12', 'pull request #145', 'US$ 0.1234', '1 min 01 s'])
    expect(page.text()).toContain(text)
  expect(page.findAll('.step strong').map((name) => name.text())).toEqual(GRAPH.steps.map(({ name }) => name))
  expect(box('approve').text()).toContain('did not run')
})

test('the type and the state of each step are in the text, and not only in the color', async () => {
  answer([makeStep('read'), makeStep('approve', 'waiting')], { state: 'waiting for a person' })
  await open()
  expect(box('read').text()).toContain('Our code, done')
  expect(box('approve').text()).toContain('You, waits for you')
  expect(box('code').text()).toContain('Model, not yet')
})

test('the highlighted step changes while the run is going', async () => {
  answer([makeStep('read'), makeStep('code', 'running')], { state: 'running' })
  await open()
  expect(box('code').attributes('aria-current')).toBe('step')
  answer([makeStep('read'), makeStep('code'), makeStep('check'), makeStep('code', 'running')], { state: 'running' })
  await vi.advanceTimersByTimeAsync(2_000)
  await flushPromises()
  expect(box('code').text()).toContain('ran 2 times')
  answer([makeStep('read'), makeStep('code'), makeStep('check', 'running')], { state: 'running' })
  await vi.advanceTimersByTimeAsync(2_000)
  await flushPromises()
  expect(box('check').attributes('aria-current')).toBe('step')
  expect(box('code').attributes('aria-current')).toBeUndefined()
  expect(page.get('[aria-live]').text()).toBe('Running, step check')
  // The graph is only of the program, so one question is enough.
  expect(fetched.mock.calls.filter(([path]) => path === '/api/graph')).toHaveLength(1)
})

test('a type that the page does not know appears with its own name', async () => {
  answer([], {}, { ...GRAPH, steps: [...GRAPH.steps, { name: 'announce', kind: 'robot' }] })
  await open()
  expect(box('announce').text()).toContain('robot')
})

test('a run from before the steps were recorded says so', async () => {
  answer([])
  await open()
  expect(page.text()).toContain('This run is from before the steps were recorded.')
})

test('a run that does not exist says so', async () => {
  fetched.mockImplementation(async (path) =>
    path === '/api/graph' ? Response.json(GRAPH) : Response.json({ detail: 'there is no run 9-zz' }, { status: 404 }),
  )
  await open('/runs/9-zz')
  expect(page.get('[role=alert]').text()).toContain('there is no run 9-zz')
  expect(page.find('.step').exists()).toBe(false)
})
