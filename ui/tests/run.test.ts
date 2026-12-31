import { type DOMWrapper, flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Attempt, Run, Step, StepDetails } from '../src/api'
import App from '../src/App.vue'
import { choices } from '../src/sections'
import { routes } from '../src/router'
import { makeAttempt, makeDetails, makeRun, makeStep, PIPELINE } from './make'

const fetched = vi.fn<(path: string) => Promise<Response>>()
let page: VueWrapper

let attempts: Attempt[] = []
/** What each step did, by its number. */
let details: Record<string, Partial<StepDetails>> = {}
const answer = (steps: Step[], run: Partial<Run> = {}, pipeline = PIPELINE) =>
  fetched.mockImplementation(async (path) => {
    const number = /\/steps\/(\d+)$/.exec(path)?.[1]
    if (number) return Response.json(makeDetails(details[number]))
    return Response.json({ run: makeRun(run), pipeline, steps, attempts, stop: null })
  })

async function open(path = '/runs/12-1f3a9c07') {
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push(path)
  page = mount(App, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
  return router
}
const detail = () => page.get('.sheet')
const section = (name: string) => page.get<HTMLDetailsElement>(`[data-section=${name}]`)
const nameOf = (visit: DOMWrapper<Element>) => visit.get('strong').text().replace(',', '')
const visits = () => page.findAll('button.visit')
async function click(name: string) {
  await box(name).trigger('click')
  await flushPromises()
}
const box = (name: string) => visits().findLast((one) => nameOf(one) === name)!

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', fetched)
  localStorage.clear()
  for (const name of Object.keys(choices)) delete choices[name]
  details = {}
  attempts = []
})
afterEach(() => {
  page.unmount()
  fetched.mockReset()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

test('the page has the facts of the run and its steps, in order', async () => {
  answer(['read', 'code', 'check', 'publish'].map((name) => makeStep(name)), { pull_request: 145 })
  await open()
  expect(page.get('h1').text()).toBe('Add a health check')
  expect(document.title).toBe('Add a health check, platform.ai')
  for (const text of ['Finished', 'Issue #12', 'pull request #145', 'US$ 0.1234', '1 min 01 s'])
    expect(page.text()).toContain(text)
  expect(visits().map(nameOf)).toEqual(['read', 'code', 'check', 'publish'])
  expect(section('steps').text()).toContain('4 steps, all done')
})

test('the type and the state of each step are in the text, and not only in the color', async () => {
  answer([makeStep('read'), makeStep('approve', 'waiting')], { state: 'waiting for a person' })
  await open()
  expect(box('read').text()).toBe('read, 1 s, Our code, done')
  expect(box('approve').text()).toBe('approve, waits for you, You')
  expect(section('step').get('a').attributes('href')).toBe('/approvals#run-12-1f3a9c07')
})

test('the highlighted step changes while the run is going', async () => {
  answer([makeStep('read'), makeStep('code', 'running')], { state: 'running' })
  await open()
  expect(box('code').attributes('aria-current')).toBe('step')
  answer([makeStep('read'), makeStep('code'), makeStep('check'), makeStep('code', 'running')], { state: 'running' })
  await vi.advanceTimersByTimeAsync(2_000)
  await flushPromises()
  expect(visits()).toHaveLength(4)
  expect(box('code').text()).toBe('code, running, round 2, Model')
  expect(page.findAll('.round').map((round) => round.text())).toEqual(['Round 1', 'Round 2, after check'])
  answer([makeStep('read'), makeStep('code'), makeStep('check', 'running')], { state: 'running' })
  await vi.advanceTimersByTimeAsync(2_000)
  await flushPromises()
  expect(box('check').attributes('aria-current')).toBe('step')
  expect(box('code').attributes('aria-current')).toBeUndefined()
  expect(page.get('[aria-live]').text()).toBe('Running, step check')
})

test('the page says which pipeline the run used', async () => {
  answer([makeStep('read')])
  await open()
  expect(page.get('dl.facts').text()).toContain('Pipelinewith-plan 44e00817e1b3')
})

test('a run from before the files has no name of a pipeline', async () => {
  answer([makeStep('read')], {}, { ...PIPELINE, name: null, version: null })
  await open()
  expect(page.get('dl.facts').text()).toContain('PipelineUnknown')
  expect(box('read').text()).toContain('Our code')
})

test('a step that is not in the pipeline says so', async () => {
  answer([makeStep('announce')])
  await open()
  expect(section('step').text()).toContain('Not in the pipeline')
})

test('a run from before the steps were recorded says so', async () => {
  answer([])
  await open()
  expect(page.text()).toContain('This run is from before the steps were recorded.')
})

test('a run that does not exist says so', async () => {
  fetched.mockImplementation(async () => Response.json({ detail: 'there is no run 9-zz' }, { status: 404 }))
  await open('/runs/9-zz')
  expect(page.get('[role=alert]').text()).toContain('there is no run 9-zz')
  expect(page.find('.visit').exists()).toBe(false)
  expect(page.find('.skeleton').exists()).toBe(false)
})

test('the page opens the last step, and a click opens another one', async () => {
  details = { 1: { output: [{ title: 'Text of the issue', text: 'Add it' }] }, 2: { files: ['b.py', 'a.py'] } }
  answer([makeStep('read'), { ...makeStep('code'), calls: 2, cost: 0.02, input_tokens: 12345, output_tokens: 67 }])
  const router = await open()
  expect(section('step').get('h2').text()).toBe('code')
  expect(detail().findAll('.files li').map((file) => file.text())).toEqual(['b.py', 'a.py'])
  for (const text of ['US$ 0.0200', '12,345', 'Calls to the model']) expect(detail().text()).toContain(text)
  await click('read')
  expect(section('step').get('h2').text()).toBe('read')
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
  await visits()[0]!.trigger('click')
  await flushPromises()
  expect(detail().text()).toContain('first.py')
  expect(detail().text()).not.toContain('second.py')
})

test('a section stays as the person left it, in another step too', async () => {
  details = { 1: { output: [{ title: 'Text', text: 'One' }] }, 2: { output: [{ title: 'Text', text: 'Two' }], files: ['a.py'] } }
  answer([makeStep('read'), makeStep('code')])
  await open()
  expect(section('result').element.open).toBe(true)
  expect(section('files').element.open).toBe(false)
  expect(section('files').get('summary').text()).toContain('1 file')
  section('result').element.open = false
  await section('result').trigger('toggle')
  await click('read')
  expect(section('result').text()).toContain('One')
  expect(section('result').element.open).toBe(false)
  expect(JSON.parse(localStorage.getItem('platform.ai sections')!)).toEqual({ result: false })
})

test('a skeleton has the place of what did not load yet', async () => {
  let load: (answer: Response) => void = () => {}
  fetched.mockImplementation(() => new Promise((resolve) => (load = resolve)))
  await open()
  expect(page.findAll('.skeleton').length).toBeGreaterThan(5)
  expect(page.get('[role=status]').text()).toBe('Loading the run…')
  load(Response.json({ run: makeRun(), pipeline: PIPELINE, steps: [makeStep('code')] }))
  await flushPromises()
  // The run is here, and the details of its step are not.
  expect(page.get('h1').text()).toBe('Add a health check')
  expect(page.get('[role=status]').text()).toBe('Loading the details…')
  expect(section('result').find('.skeleton').exists()).toBe(true)
  load(Response.json(makeDetails({ output: [{ title: 'Answer', text: 'It works' }] })))
  await flushPromises()
  expect(page.find('.skeleton').exists()).toBe(false)
  expect(section('result').text()).toContain('It works')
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
  expect(page.find('.sheet img, .sheet script').exists()).toBe(false)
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

test('each attempt says its worker and its code, and the newest comes first', async () => {
  attempts = [
    makeAttempt(1, { state: 'disappeared', ended_at: null, calls: 2 }),
    makeAttempt(2, { worker: 'computer:42', kind: 'terminal', state: 'failed', reason: 'GitHub is down', commit: null, calls: 0 }),
    makeAttempt(3, { worker: '9e8d7c6b5a40', has_changes: true, state: 'running', ended_at: null, calls: 1 }),
  ]
  answer([makeStep('read')], { state: 'running' })
  await open()
  // It is there for who looks for it.
  expect(section('attempts').element.open).toBe(false)
  const [third, second, first] = page.findAll('.attempts li').map((item) => item.text())
  for (const text of ['Attempt 3', 'Running', '9e8d7c6b5a40', '0123456789ab', 'with changes that are not in it', 'Still working'])
    expect(third).toContain(text)
  for (const text of ['Attempt 2', 'Failed', 'GitHub is down', 'computer:42', 'in a terminal', 'Unknown'])
    expect(second).toContain(text)
  expect(first).toContain('Its worker disappeared, and never said how it ended.')
  expect(first).not.toContain('Running')
  expect(section('attempts').text()).not.toContain('before the attempts were recorded')
})

test('a run from before the attempts were recorded says that they are unknown', async () => {
  answer([makeStep('read')])
  await open()
  expect(section('attempts').text()).toContain('workers and the commit of their code are unknown')
})

test('the calls that no attempt explains are counted apart', async () => {
  attempts = [makeAttempt(3, { calls: 2 })]
  answer([makeStep('read')], { calls: 3 })
  await open()
  expect(section('attempts').text()).toContain('1 call to the model came before the attempts were recorded')
})

test('a run that waits for a worker has no attempt yet', async () => {
  answer([], { state: 'waiting', calls: 0 })
  await open()
  expect(section('attempts').text()).toContain('No attempt started yet.')
})

test('a team is in the box of its supervisor, and its steps say who called them', async () => {
  const steps = [
    { name: 'read', kind: 'code' as const, called_by: null },
    { name: 'build', kind: 'model' as const, called_by: null },
    { name: 'build/coder', kind: 'model' as const, called_by: 'build' },
    { name: 'check', kind: 'code' as const, called_by: 'build' },
  ]
  answer(['read', 'build', 'build/coder', 'check', 'build'].map((name) => makeStep(name)), {}, { ...PIPELINE, steps })
  await open()
  expect(page.findAll('.team')).toHaveLength(1)
  expect(page.get('.team').text()).toMatch(/^build called 1 agent, /)
  expect(visits().map(nameOf)).toEqual(['read', 'build', 'coder', 'check', 'build'])
  expect(visits()[1]!.text()).toContain('supervisor, called 1 agent')
  expect(visits()[2]!.text()).toContain('in the team of build')
  await click('coder')
  expect(detail().text()).toContain('build/coder')
})
