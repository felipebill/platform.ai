import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Run, Step, StepDetails } from '../src/api'
import App from '../src/App.vue'
import { routes } from '../src/router'
import { GRAPH, makeDetails, makeRun, makeStep } from './make'

const fetched = vi.fn<(path: string) => Promise<Response>>()
let page: VueWrapper

/** What each step did, by its number. */
let details: Record<string, Partial<StepDetails>> = {}
const answer = (steps: Step[], run: Partial<Run> = {}, graph = GRAPH) =>
  fetched.mockImplementation(async (path) => {
    const number = /\/steps\/(\d+)$/.exec(path)?.[1]
    if (number) return Response.json(makeDetails(details[number]))
    return Response.json(path === '/api/graph' ? graph : { run: makeRun(run), steps })
  })

async function open(path = '/runs/12-1f3a9c07') {
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push(path)
  page = mount(App, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
  return router
}
const detail = () => page.get('.detail')
async function click(name: string) {
  await box(name).trigger('click')
  await flushPromises()
}
const box = (name: string) => page.findAll('.step').find((one) => one.get('strong').text().startsWith(name))!

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', fetched)
  vi.stubGlobal('matchMedia', () => ({ matches: false }))
  details = {}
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

test('the page opens the last step, and a click opens another one', async () => {
  details = { 1: { output: [{ title: 'Text of the issue', text: 'Add it' }] }, 2: { files: ['b.py', 'a.py'] } }
  answer([makeStep('read'), { ...makeStep('code'), calls: 2, cost: 0.02, input_tokens: 12345, output_tokens: 67 }])
  const router = await open()
  expect(detail().get('h2').text()).toBe('code')
  expect(detail().findAll('.files li').map((file) => file.text())).toEqual(['b.py', 'a.py'])
  for (const text of ['US$ 0.0200', '12,345', 'Calls to the model']) expect(detail().text()).toContain(text)
  await click('read')
  expect(detail().get('h2').text()).toBe('read')
  expect(detail().text()).toContain('Add it')
  expect(box('read').attributes('aria-pressed')).toBe('true')
  expect(router.currentRoute.value.fullPath).toBe('/runs/12-1f3a9c07?step=1')
})

test('a step without a model shows no tokens or cost', async () => {
  answer([makeStep('read')])
  await open()
  for (const text of ['Tokens', 'Cost', 'model', 'conversation']) expect(detail().text()).not.toContain(text)
  expect(detail().text()).toContain('Attempts')
})

test('each time that a step ran has its own details', async () => {
  details = { 1: { files: ['first.py'] }, 3: { files: ['second.py'] } }
  answer([makeStep('code'), makeStep('check'), makeStep('code')])
  await open()
  expect(detail().text()).toContain('second.py')
  await detail().get('.chips button').trigger('click')
  await flushPromises()
  expect(detail().text()).toContain('first.py')
  expect(detail().text()).not.toContain('second.py')
})

test('a step that did not run cannot be opened', async () => {
  answer([makeStep('read')])
  await open()
  expect(box('publish').element.tagName).toBe('DIV')
  expect(box('read').element.tagName).toBe('BUTTON')
})

test('an error is shown, also when another attempt worked', async () => {
  answer([{ ...makeStep('read'), error: 'GitHub is down', attempts: 2 }, { ...makeStep('code', 'failed'), error: 'Too long' }], {
    state: 'failed',
  })
  await open()
  expect(detail().text()).toContain('It stopped here: Too long')
  await click('read')
  expect(detail().text()).toContain('An attempt before it failed: GitHub is down')
})

test('the changes are a diff', async () => {
  const diff = '--- /dev/null\n+++ b/a.py\n@@ -0,0 +1,2 @@\n+one\n+two'
  details = { 1: { changes: [{ path: 'a.py', diff }] } }
  answer([makeStep('check')])
  await open()
  expect(page.get('.diff figcaption').text()).toBe('a.py new file, +2 −0')
  expect(page.findAll('.diff .add').map((line) => line.text())).toEqual(['+one', '+two'])
})

test('HTML of a model or of GitHub is only text', async () => {
  const html = '<img src=x onerror=alert(1)><script>alert(1)</script>'
  details = {
    1: {
      input: [{ title: html, text: html }],
      output: [{ title: html, text: html }],
      files: [html],
      changes: [{ path: html, diff: `--- a/x\n+++ b/x\n+${html}` }],
    },
  }
  answer([{ ...makeStep('code', 'failed'), error: html, agent: html }], { state: 'failed' })
  await open()
  expect(page.find('.detail img, .detail script').exists()).toBe(false)
  expect(detail().text().split(html)).toHaveLength(10)
})

test('the details update until the run is over', async () => {
  const asked = () => fetched.mock.calls.filter(([path]) => path.includes('/steps/')).length
  answer([makeStep('code', 'running')], { state: 'running' })
  await open()
  expect(asked()).toBe(1)
  details = { 1: { output: [{ title: 'Answer', text: 'It works' }] } }
  await vi.advanceTimersByTimeAsync(2_000)
  await flushPromises()
  expect(detail().text()).toContain('It works')
  answer([makeStep('code')])
  await vi.advanceTimersByTimeAsync(2_000)
  await flushPromises()
  const before = asked()
  await vi.advanceTimersByTimeAsync(60_000)
  expect(asked()).toBe(before)
})

test('a conversation that was deleted says so', async () => {
  answer([makeStep('code')])
  await open()
  expect(detail().text()).toContain('There is no conversation of this step')
})
