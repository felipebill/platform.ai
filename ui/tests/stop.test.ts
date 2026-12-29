import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Run, Stop } from '../src/api'
import App from '../src/App.vue'
import { routes } from '../src/router'
import { GRAPH, makeDetails, makeRun, makeStep } from './make'

const fetched = vi.fn<(path: string, options?: RequestInit) => Promise<Response>>()
let page: VueWrapper
let run: Run
let stop: Stop | null
let sent: unknown[]
let answer: () => Response

const makeStop = (changes: Partial<Stop> = {}): Stop => ({
  code: '7-1-3',
  step: 'publish',
  problem: '',
  command: '',
  max_cost: 2,
  max_calls: 60,
  max_seconds: 1800,
  ...changes,
})

async function serve(path: string, options?: RequestInit) {
  if (options?.method === 'POST') {
    sent.push([path, JSON.parse(options.body as string)])
    return answer()
  }
  if (path === '/api/graph') return Response.json(GRAPH)
  if (path.includes('/steps/')) return Response.json(makeDetails())
  return Response.json({ run, steps: [makeStep('publish', 'failed')], stop })
}
async function open() {
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push('/runs/12-1f3a9c07')
  page = mount(App, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
}
const button = () => page.find<HTMLButtonElement>('.stop button')

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', fetched.mockImplementation(serve))
  run = makeRun({ state: 'failed', cost: 0.5, calls: 21, seconds: 1700 })
  stop = makeStop()
  sent = []
  answer = () => {
    run = { ...run, state: 'waiting' }
    stop = null
    return Response.json({ is_new: true })
  }
})
afterEach(() => {
  page.unmount()
  fetched.mockReset()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

test('the page shows where the run goes on, and what is left of its limits', async () => {
  await open()
  const text = page.get('.stop').text().replace(/\s+/g, ' ')
  expect(text).toContain('It goes on from the step publish.')
  expect(text).toContain('US$ 1.5000 of US$ 2.0000')
  expect(text).toContain('39 of 60')
  expect(text).toContain('1 min 40 s of 30 min 00 s')
})

test('two clicks send one request, and the run goes to the queue', async () => {
  await open()
  button().element.focus()
  void button().trigger('click')
  void button().trigger('click')
  await flushPromises()
  expect(sent).toEqual([['/api/runs/12-1f3a9c07/continue', { stop: '7-1-3' }]])
  expect(button().exists()).toBe(false)
  expect(page.get('.queue').text()).toContain('The run is in the queue')
  expect(document.activeElement).toBe(page.get('.queue').element)
})

test('a run that somebody else continued says so', async () => {
  answer = () => {
    run = { ...run, state: 'running' }
    stop = null
    return Response.json({ is_new: false })
  }
  await open()
  await button().trigger('click')
  await flushPromises()
  expect(page.text()).toContain('It had already continued')
})

test('without a way to continue there is no button, and the page says why', async () => {
  stop = makeStop({ problem: 'The guardrails refused it.', command: 'platform-agent send-back 12-1f3a9c07' })
  run.cost = 2.5
  await open()
  expect(button().exists()).toBe(false)
  expect(page.get('.stop').text()).toContain('The guardrails refused it.')
  expect(page.get('.stop code').text()).toBe('platform-agent send-back 12-1f3a9c07')
  // Never less than nothing.
  expect(page.get('.stop').text()).toContain('US$ 0.0000 of')
})

test('a refusal of the server stays on the page', async () => {
  answer = () => Response.json({ detail: 'the run cannot continue' }, { status: 409 })
  await open()
  await button().trigger('click')
  await flushPromises()
  expect(page.get('.stop [role=alert]').text()).toContain('the run cannot continue')
  expect(button().attributes('aria-disabled')).toBe('false')
})

test('a run that waits for a person has its own link, and no button to continue', async () => {
  run.state = 'waiting for a person'
  stop = null
  await open()
  expect(page.find('.stop').exists()).toBe(false)
})
