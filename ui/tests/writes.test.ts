import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Write, WriteList } from '../src/api'
import App from '../src/App.vue'
import { routes } from '../src/router'

const fetched = vi.fn<(path: string) => Promise<Response>>()
let page: VueWrapper

const makeWrite = (changes: Partial<Write> = {}): Write => ({
  id: 1,
  run_id: '12-1f3a9c07',
  step: 'publish',
  agent: 'coder',
  repository: 'me/app',
  kind: 'pull request',
  target: 'agent/issue-12',
  state: 'done',
  attempts: 1,
  result: 'https://github.com/me/app/pull/50',
  error: '',
  created_at: new Date().toISOString(),
  has_page: true,
  ...changes,
})

async function open(list: Partial<WriteList>, path = '/writes') {
  fetched.mockImplementation(async () => Response.json({ writes: [], counts: {}, agents: ['', 'coder'], ...list }))
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push(path)
  page = mount(App, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
  return router
}
const asked = () => fetched.mock.calls.at(-1)![0]
const rows = () => page.findAll('.writes li')

beforeEach(() => vi.stubGlobal('fetch', fetched))
afterEach(() => {
  page.unmount()
  fetched.mockReset()
  vi.unstubAllGlobals()
})

test('a write shows what it was, who did it and its link', async () => {
  await open({ writes: [makeWrite({ attempts: 2 })], counts: { done: 1 } })
  const text = rows()[0]!.text()
  for (const part of ['Done', 'pull request', 'agent/issue-12', '12-1f3a9c07', 'step publish', 'coder', '2 attempts'])
    expect(text).toContain(part)
  expect(rows()[0]!.findAll('a').map((link) => link.attributes('href'))).toEqual([
    'https://github.com/me/app/pull/50',
    '/runs/12-1f3a9c07',
  ])
})

test('a failure shows its error, and only a page of GitHub is a link', async () => {
  await open({
    writes: [
      makeWrite({ id: 3, state: 'started', result: '' }),
      makeWrite({ id: 2, state: 'failed', result: '', error: '403 Forbidden', has_page: false }),
      makeWrite({ id: 1, run_id: '', agent: '', result: 'javascript:alert(1)' }),
    ],
    counts: { started: 1, failed: 1, done: 1 },
  })
  const [unknown, failed, source] = rows()
  expect(unknown!.text()).toContain('Unknown')
  expect(failed!.text()).toContain('403 Forbidden')
  expect(failed!.find('a').exists()).toBe(false)
  expect(source!.text()).toContain('the source')
  expect(source!.find('a').exists()).toBe(false)
})

test('the filters are in the address and go to the server', async () => {
  const router = await open({ writes: [makeWrite()], counts: { done: 1 } }, '/writes?run=12-a')
  expect(asked()).toBe('/api/writes?limit=100&run=12-a')
  await page.findAll('.chips button')[1]!.trigger('click')
  await flushPromises()
  expect(asked()).toBe('/api/writes?limit=100&run=12-a&state=failed')
  // The source has no agent, which is not the same as all of them.
  await page.get('select').setValue('')
  await flushPromises()
  expect(asked()).toBe('/api/writes?limit=100&run=12-a&agent=&state=failed')
  await page.get('select').setValue('all agents')
  await flushPromises()
  expect(router.currentRoute.value.query).toEqual({ run: '12-a', state: 'failed' })
})

test('a long list says what is missing and shows more', async () => {
  await open({ writes: [makeWrite()], counts: { done: 250, failed: 3 } }, '/writes?state=done')
  expect(page.text()).toContain('Only 1 of 250 writes are here.')
  await page.get('.more').trigger('click')
  await flushPromises()
  expect(asked()).toBe('/api/writes?limit=200&state=done')
})

test('nothing can be changed', async () => {
  await open({ writes: [makeWrite()], counts: { done: 1 } })
  expect(page.findAll('.writes button, .writes input, form, textarea')).toHaveLength(0)
  expect(fetched.mock.calls.every(([path]) => path.startsWith('/api/writes?'))).toBe(true)
})
