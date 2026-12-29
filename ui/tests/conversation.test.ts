import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Run, RunMessage } from '../src/api'
import App from '../src/App.vue'
import { fields, mark, target } from '../src/conversation'
import { routes } from '../src/router'
import { makeRun } from './make'

const PART = 3
const fetched = vi.fn<(path: string) => Promise<Response>>()
let page: VueWrapper
let run: Run
let all: RunMessage[]
let isRecorded: boolean

const makeMessage = (number: number, changes: Partial<RunMessage> = {}): RunMessage => ({
  number,
  step: 'code',
  agent: 'coder',
  kind: 'message',
  role: 'assistant',
  text: `text ${number}`,
  tools: [],
  asked: 0,
  decision: null,
  at: '2026-01-02T10:00:00Z',
  input_tokens: null,
  output_tokens: null,
  cached_tokens: null,
  reasoning_tokens: null,
  cost: null,
  total_cost: null,
  ...changes,
})
const makeTool = (number: number, output: string | null) =>
  makeMessage(number, { kind: 'tool_call', role: '', text: '', tools: [{ name: 'read_file', input: '{"path": "src/app.py"}', output }] })

/** The same rules as in the API. */
async function serve(path: string) {
  const { pathname, searchParams } = new URL(path, 'http://here')
  if (!pathname.endsWith('/messages')) return Response.json(pathname === '/api/graph' ? { steps: [], edges: [] } : { run, steps: [] })
  const found = all.filter(({ text }) => text.includes(searchParams.get('search') ?? ''))
  const before = searchParams.get('before')
  const messages = before
    ? found.filter(({ number }) => number < Number(before)).slice(-PART)
    : found.filter(({ number }) => number > Number(searchParams.get('after') ?? 0)).slice(0, PART)
  return Response.json({
    messages,
    count: found.length,
    has_earlier: messages.length > 0 && found[0] !== messages[0],
    has_later: messages.length > 0 && found.at(-1) !== messages.at(-1),
    is_recorded: isRecorded,
  })
}

async function open(end = '') {
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push(`/runs/12-1f3a9c07/conversation${end}`)
  page = mount(App, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
  return router
}
const shown = () => page.findAll('.message .number').map((link) => Number(link.text().split('#')[1]))
async function press(name: string) {
  await page.findAll('main button').find((button) => button.text() === name)!.trigger('click')
  await flushPromises()
}
async function pass(ms: number) {
  await vi.advanceTimersByTimeAsync(ms)
  await flushPromises()
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', fetched.mockImplementation(serve))
  Element.prototype.scrollIntoView = vi.fn()
  run = makeRun()
  all = Array.from({ length: 8 }, (_, n) => makeMessage(n + 1))
  isRecorded = true
})
afterEach(() => {
  page?.unmount()
  fetched.mockReset()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

test('a long conversation comes in parts', async () => {
  await open()
  expect(shown()).toEqual([1, 2, 3])
  expect(page.text()).toContain('3 of 8 messages')
  await press('Show more messages')
  expect(shown()).toEqual([1, 2, 3, 4, 5, 6])
  const more = page.findAll('main button').at(-1)!
  ;(more.element as HTMLElement).focus()
  await press('Show more messages')
  // The button is gone.
  expect(document.activeElement?.id).toBe('message-6')
  page.unmount()
  await open()
  await press('Go to the end')
  expect(shown()).toEqual([6, 7, 8])
  await press('Show earlier messages')
  expect(shown()).toEqual([3, 4, 5, 6, 7, 8])
  expect(page.text()).not.toContain('Show more messages')
})

test('a link opens the part of its message', async () => {
  await open('#message-5')
  expect(shown()).toEqual([5, 6, 7])
  expect(document.activeElement?.id).toBe('message-5')
  expect(page.get('.chosen').attributes('id')).toBe('message-5')
})

test('a link to a result opens its call, and one after the end opens the end', async () => {
  all.splice(4, 1)
  const router = await open('#message-4')
  await router.push('#message-5')
  await flushPromises()
  expect(document.activeElement?.id).toBe('message-4')
  await router.push('#message-99')
  await flushPromises()
  expect(shown()).toEqual([6, 7, 8])
  expect(document.activeElement?.id).toBe('message-8')
})

test('the search stays in the address, and a result opens in its place', async () => {
  all[6] = makeMessage(7, { text: 'Fix the login' })
  const router = await open()
  await page.get('input').setValue('login')
  await pass(300)
  expect(router.currentRoute.value.query).toEqual({ search: 'login' })
  expect(shown()).toEqual([7])
  expect(page.get('mark').text()).toBe('login')
  expect(page.text()).toContain('1 message with “login”')
  await page.get('.message .number').trigger('click')
  await flushPromises()
  expect(shown()).toEqual([7, 8])
  expect(page.get<HTMLInputElement>('input').element.value).toBe('')

  await page.get('input').setValue('nothing like this')
  await pass(300)
  expect(page.text()).toContain('No message has this text')
})

test('a tool opens to show its input and output', async () => {
  all = [makeTool(1, 'print("hello")'), makeTool(2, null), makeTool(3, '')]
  await open()
  const tools = page.findAll<HTMLDetailsElement>('.tool')
  expect(tools.map(({ element }) => element.open)).toEqual([false, false, false])
  expect(tools[0]!.get('summary').text()).toBe('read_file src/app.py')
  expect(tools[0]!.findAll('pre').map((pre) => pre.text())).toEqual(['{"path": "src/app.py"}', 'print("hello")'])
  expect(tools[1]!.text()).toContain('The run stopped before the answer.')
  expect(tools[2]!.text()).toContain('Empty.')
})

test('a run at work adds its messages, and the result of a tool', async () => {
  run = makeRun({ state: 'running' })
  all = [makeMessage(1), makeTool(2, null)]
  await open()
  expect(page.get('.tool').text()).toContain('Still at work.')
  all = [makeMessage(1), makeTool(2, 'the text'), makeMessage(4)]
  await pass(2_000)
  expect(shown()).toEqual([1, 2, 4])
  expect(page.get('.tool').text()).toContain('the text')
})

test('a failed run is read until its error', async () => {
  run = makeRun({ state: 'failed' })
  all = [makeMessage(1), makeMessage(2, { kind: 'error', role: '', text: 'GitHub is down' })]
  await open()
  expect(page.findAll('.message').at(-1)!.text()).toContain('GitHub is down')
})

test('HTML is only text', async () => {
  const bad = '<img src=x onerror=alert(1)>'
  all = [makeMessage(1, { text: bad }), makeTool(2, bad)]
  await open('?search=img')
  expect(page.text()).toContain(bad)
  expect(page.find('main img').exists()).toBe(false)
})

test.each<[Partial<Run>, string]>([
  [{ calls: 3 }, 'The conversation of this run was deleted.'],
  [{ calls: 0, state: 'running' }, 'No agent said anything yet.'],
  [{ calls: 0, state: 'failed' }, 'No agent worked in this run'],
])('an empty conversation says why: %o', async (changes, reason) => {
  run = makeRun(changes)
  all = []
  isRecorded = false
  await open()
  expect(page.text()).toContain(reason)
  expect(page.find('input').exists()).toBe(false)
})

test('a problem is explained, and can be tried again', async () => {
  fetched.mockImplementation(async (path) => (path.includes('/messages') ? Response.json({ detail: 'the database is down' }, { status: 503 }) : serve(path)))
  await open()
  expect(page.get('[role=alert]').text()).toContain('the database is down')
  fetched.mockImplementation(serve)
  await press('Try now')
  expect(shown()).toEqual([1, 2, 3])
  expect(page.find('[role=alert]').exists()).toBe(false)
})

test('the text that a person searches is not a pattern', () => {
  expect(mark('a.b axb', 'a.b')).toEqual(['', 'a.b', ' axb'])
  expect(mark('Login', ' LOGIN ')).toEqual(['', 'Login', ''])
  expect(mark('(', '(')).toHaveLength(3)
  expect(mark('text', ' ')).toEqual(['text'])
})

test('an answer with fields has one in each line', () => {
  expect(fields('{"approved": true}')).toBe('{\n  "approved": true\n}')
  for (const text of ['Done', '{not json', '3']) expect(fields(text)).toBe('')
})

test('a tool shows what it worked on', () => {
  expect(target('{"limit": 3, "path": "a.py"}')).toBe('a.py')
  expect(target('{"title": "Fix\\nmore"}')).toBe('Fix')
  for (const input of ['{}', 'null', '{"text": [hidden]']) expect(target(input)).toBe('')
})
