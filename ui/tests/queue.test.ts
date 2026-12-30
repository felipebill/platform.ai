import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Queue, QueuedTask } from '../src/api'
import App from '../src/App.vue'
import { routes } from '../src/router'
import { ago } from '../src/runs'

const fetched = vi.fn<(path: string, options?: RequestInit) => Promise<Response>>()
let page: VueWrapper
let queue: Queue
let sent: unknown[]
let answer: () => Response | Promise<Response>

const makeTask = (changes: Partial<QueuedTask> = {}): QueuedTask => ({
  id: 'r1',
  repository: 'me/app',
  issue: 12,
  title: 'Add a health check',
  agent: 'coder',
  state: 'running',
  run_id: '12-1f3a9c07',
  step: 'code',
  attempts: 2,
  since: new Date(Date.now() - 3 * 60_000).toISOString(),
  worker: '3f2a9b1c0d2e',
  reason: '',
  is_published: true,
  stop: null,
  ...changes,
})
const failure = makeTask({ state: 'failed', worker: null, reason: 'GitHub is down', stop: '7-1-3' })

async function open(tasks: QueuedTask[], changes: Partial<Queue> = {}) {
  const counts: Record<string, number> = {}
  for (const { state } of tasks) counts[state] = (counts[state] ?? 0) + 1
  queue = { tasks, counts, knows_workers: true, ...changes }
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push('/queue')
  page = mount(App, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
}
const part = (name: string) => page.get(`section[aria-labelledby=${name}]`)

beforeEach(() => {
  sent = []
  answer = () => Response.json({ is_new: true })
  fetched.mockImplementation(async (path, options) => {
    if (options?.method !== 'POST') return Response.json(queue)
    sent.push([path, JSON.parse(options.body as string)])
    return answer()
  })
  vi.stubGlobal('fetch', fetched)
})
afterEach(() => {
  page?.unmount()
  fetched.mockReset()
  vi.unstubAllGlobals()
})

test('each task is in its part, with its worker, its step and how long', async () => {
  await open([
    makeTask(),
    makeTask({ id: 'r3', state: 'waiting', title: 'The newest', worker: null, attempts: 0 }),
    makeTask({ id: 'r2', state: 'waiting', title: 'The oldest', worker: null, attempts: 1, is_published: false, run_id: null }),
    failure,
  ], { counts: { running: 1, waiting: 2, failed: 1, finished: 40 } })
  for (const text of ['With a worker 1', 'Running', '3f2a9b1c0d2e', 'step code', 'attempt 2', 'working for 3 min'])
    expect(part('working').text()).toContain(text)
  const [first, second] = part('waiting').findAll('li')
  // The first one to be taken comes first, and it has no page yet.
  expect(first!.text()).toContain('The oldest')
  expect(first!.text()).toContain('It is not in Kafka yet')
  expect(first!.text()).toContain('1 attempt before')
  expect(first!.find('a[href^="/runs/"]').exists()).toBe(false)
  expect(second!.text()).toContain('waits for 3 min')
  expect(second!.text()).not.toContain('Kafka')
  expect(part('failed').text()).toContain('GitHub is down')
  expect(page.text()).toContain('40 finished')
  // Only what failed can run again.
  expect(page.findAll('.tasks button')).toHaveLength(1)
})

test('a task without a lock has a warning, until another worker continues it', async () => {
  await open([makeTask({ state: 'stopped' })])
  expect(part('working').text()).toContain('Its worker probably stopped')
  queue = { ...queue, tasks: [makeTask({ worker: '9e8d7c6b5a40', attempts: 3 })] }
  document.dispatchEvent(new Event('visibilitychange'))
  await flushPromises()
  expect(part('working').text()).not.toContain('probably stopped')
  expect(part('working').text()).toContain('9e8d7c6b5a40')
})

test('without Redis the page says that it does not know', async () => {
  await open([makeTask({ worker: null })], { knows_workers: false })
  expect(page.text()).toContain('Nobody knows if the workers are alive')
  expect(part('working').text()).toContain('unknown')
})

test('two clicks run a failed task again only once', async () => {
  await open([failure])
  let end: (response: Response) => void = () => {}
  answer = () => new Promise((resolve) => (end = resolve))
  const button = page.get('.tasks button')
  await button.trigger('click')
  await button.trigger('click')
  queue = { ...queue, tasks: [makeTask({ state: 'waiting', worker: null })], counts: { waiting: 1 } }
  end(Response.json({ is_new: true }))
  await flushPromises()
  expect(sent).toEqual([['/api/runs/12-1f3a9c07/continue', { stop: '7-1-3' }]])
  expect(page.text()).toContain('"Add a health check" is in the queue again.')
  expect(part('waiting').findAll('li')).toHaveLength(1)
  expect(part('failed').text()).toContain('No task failed.')
})

test('a task that cannot run again says why', async () => {
  await open([failure])
  answer = () => Response.json({ detail: 'the guardrails refused it' }, { status: 409 })
  await page.get('.tasks button').trigger('click')
  await flushPromises()
  expect(page.get('[role=alert]').text()).toContain('the guardrails refused it')
  answer = () => Response.json({ is_new: false })
  await page.get('.tasks button').trigger('click')
  await flushPromises()
  expect(page.text()).toContain('had already continued')
})

test('an empty queue says so', async () => {
  await open([])
  for (const text of ['No worker has a task now.', 'Nothing waits for a worker.', 'No task failed.'])
    expect(page.text()).toContain(text)
})

test.each([
  [20, 'less than a minute'],
  [59 * 60, '59 min'],
  [65 * 60, '1 h 05 min'],
  [30 * 3600, '1 day'],
  [-5, 'less than a minute'],
])('%i seconds ago is "%s"', (seconds, text) => {
  const now = new Date()
  expect(ago(new Date(now.getTime() - seconds * 1000).toISOString(), now)).toBe(text)
})
