import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Answer, NewAnswer, Plan } from '../src/api'
import App from '../src/App.vue'
import { routes } from '../src/router'
import { makeRun } from './make'

const fetched = vi.fn<(path: string, options?: RequestInit) => Promise<Response>>()
let page: VueWrapper
let plans: Plan[]
let sent: NewAnswer[]

const makePlan = (changes: Partial<Plan> = {}): Plan => ({
  code: '1f3a9c07',
  run: makeRun({ state: 'waiting for a person' }),
  kind: 'plan',
  title: '',
  summary: 'Add a section with the command.',
  files: [{ path: 'README.md', change: 'Add how to run.' }],
  changes: [],
  problems: [],
  reply: '',
  answer: null,
  ...changes,
})
const makeAnswer = (changes: Partial<Answer> = {}): Answer => ({
  plan: '1f3a9c07',
  run_id: '12-1f3a9c07',
  approved: true,
  text: '',
  by: 'ana',
  place: '127.0.0.1:4100',
  at: new Date().toISOString(),
  ...changes,
})

/** The first answer of each plan counts, as in the server. */
async function serve(_path: string, options?: RequestInit) {
  if (options?.method !== 'POST') return Response.json(plans)
  const body = JSON.parse(options.body as string) as NewAnswer
  sent.push(body)
  const plan = plans.find(({ code }) => code === body.plan)!
  plan.answer ??= makeAnswer({ approved: body.approved, text: body.text ?? '' })
  plan.run = { ...plan.run, state: 'waiting' }
  return Response.json(plan.answer)
}

async function open(path = '/approvals') {
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push(path)
  page = mount(App, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
}
async function press(name: string) {
  await page.findAll('.plan button').find((button) => button.text().startsWith(name))!.trigger('click')
  await flushPromises()
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', fetched.mockImplementation(serve))
  Element.prototype.scrollIntoView = vi.fn()
  plans = [makePlan()]
  sent = []
})
afterEach(() => {
  page.unmount()
  fetched.mockReset()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

test('an approval sends the code of the plan, and shows the answer without buttons', async () => {
  await open()
  for (const text of ['Add a health check', 'Add a section with the command.', 'README.md', 'Add how to run.'])
    expect(page.get('.plan').text()).toContain(text)
  await page.get('textarea').setValue('  Keep it short. ')
  await press('Approve')
  expect(sent).toEqual([{ plan: '1f3a9c07', approved: true, text: 'Keep it short.' }])
  expect(page.get('.answered').text()).toMatch(/^Approved by ana, Today .* in 127\.0\.0\.1:4100/)
  expect(page.get('.answered').text()).toContain('platform-agent continue 12-1f3a9c07')
  expect(page.findAll('.plan button, .plan textarea')).toHaveLength(0)
  expect(document.activeElement).toBe(page.get('.plan').element)
})

test('a rejection needs a reason', async () => {
  await open()
  await press('Reject')
  expect(sent).toEqual([])
  expect(page.get('[role=alert]').text()).toContain('Say what has to change')
  expect(document.activeElement).toBe(page.get('textarea').element)
  await page.get('textarea').setValue('Use another title')
  await press('Reject')
  expect(sent).toEqual([{ plan: '1f3a9c07', approved: false, text: 'Use another title' }])
  expect(page.find('[role=alert]').exists()).toBe(false)
})

test('two clicks send one answer', async () => {
  await open()
  const button = page.get('.plan .primary')
  await Promise.all([button.trigger('click'), button.trigger('click')])
  await flushPromises()
  expect(sent).toHaveLength(1)
})

test('when another answer came first, it is the one that is shown', async () => {
  await open()
  plans[0]!.answer = makeAnswer({ approved: false, text: 'No' })
  await press('Approve')
  expect(page.get('[role=alert]').text()).toContain('already had another answer')
  expect(page.get('.answered').text()).toContain('Rejected')
})

test('an answer that was not saved keeps the text', async () => {
  await open()
  await page.get('textarea').setValue('A long text')
  fetched.mockImplementation(async (path, options) =>
    options?.method === 'POST'
      ? Response.json({ detail: 'there is a newer plan, so read it before you answer' }, { status: 409 })
      : serve(path),
  )
  await press('Approve')
  expect(page.get('[role=alert]').text()).toContain('there is a newer plan')
  expect(page.get('textarea').element.value).toBe('A long text')
})

test('what the person writes stays while the page updates', async () => {
  await open()
  await page.get('textarea').setValue('Half of a')
  plans = [makePlan({ code: '22222222', run: makeRun({ id: '13-b', state: 'waiting for a person' }) }), makePlan()]
  await vi.advanceTimersByTimeAsync(10_000)
  await flushPromises()
  expect(page.findAll('textarea').map((field) => field.element.value)).toEqual(['', 'Half of a'])
})

test('a link comes to the plan of a run that waits', async () => {
  plans = [makePlan({ code: '22222222', run: makeRun({ id: '13-b', state: 'waiting for a person' }) }), makePlan(), makePlan({ code: '33333333', answer: makeAnswer({ approved: false }) })]
  await open('/approvals#run-12-1f3a9c07')
  expect(document.activeElement?.id).toBe('plan-1f3a9c07')
})

test('nothing waits, and a plan of before shows its answer', async () => {
  plans = [makePlan({ run: makeRun(), answer: makeAnswer() })]
  await open()
  expect(page.text()).toContain('Nothing waits for you')
  expect(page.text()).toContain('Answered in the last 7 days')
  expect(page.find('.plan button').exists()).toBe(false)
  expect(page.get('.answered').text()).not.toContain('in the queue')
})

test('HTML of a plan is only text', async () => {
  const html = '<img src=x onerror=alert(1)>'
  plans = [makePlan({ summary: html, files: [{ path: html, change: html }], answer: makeAnswer({ text: html, by: html }) })]
  await open()
  expect(page.find('img').exists()).toBe(false)
})

test('a change shows its diff, what is open and what the agent answered', async () => {
  const html = '<img src=x onerror=alert(1)>'
  const diff = `--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-old\n+${html}`
  const waiting = { kind: 'change', title: 'docs: explain', changes: [{ path: 'a.py', diff }] } as const
  plans = [makePlan({ ...waiting, changes: [...waiting.changes], problems: [{ file: 'a.py', reason: html }], reply: 'I use uv now.' })]
  await open()
  for (const text of ['docs: explain', 'I use uv now.', 'Problems that are still open', 'a.py +1 −1', 'change 1f3a9c07'])
    expect(page.get('.plan').text()).toContain(text)
  expect(page.find('.plan img').exists()).toBe(false)
  await page.get('textarea').setValue('Use uv')
  await press('Reject and send it back')
  expect(sent).toEqual([{ plan: '1f3a9c07', approved: false, text: 'Use uv' }])
  expect(page.get('.answered').text()).toContain('Rejected by ana')
})
