import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { AgentFile, Limit } from '../src/api'
import { describeLimit } from '../src/agents'
import AgentList from '../src/pages/AgentList.vue'
import { routes } from '../src/router'

const fetched = vi.fn<(path: string) => Promise<Response>>()
let page: VueWrapper

const limit = (name: string, value: number, is_own = true): Limit => ({ name, value, is_own })
const makeAgent = (name: string, changes: Partial<AgentFile['definition']> = {}): AgentFile => ({
  name,
  problem: '',
  definition: {
    description: `What ${name} does`,
    model: 'default',
    version: '18dd4a74f974',
    prompt: '# Prompt\n<b>Read</b> the issue.',
    tools: ['get_file_contents'],
    limits: [limit('max_cost', 0.25), limit('max_attempts', 3, false)],
    ...changes,
  },
})

async function open(...agents: AgentFile[]) {
  fetched.mockImplementation(async () => Response.json(agents))
  const router = createRouter({ history: createMemoryHistory(), routes })
  page = mount(AgentList, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
}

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

test('an agent shows its whole definition and a link to its file', async () => {
  await open(makeAgent('coder'))
  const text = page.get('.agent').text()
  for (const part of ['What coder does', 'default', '18dd4a74f974', 'get_file_contents', 'US$ 0.25'])
    expect(text).toContain(part)
  // The prompt is a text, and never HTML.
  expect(page.get('pre').element.textContent).toBe('# Prompt\n<b>Read</b> the issue.')
  expect(page.get('.agent a[target]').attributes('href')).toBe(
    'https://github.com/felipebill/platform.ai/blob/main/agents/definitions/coder.yaml',
  )
  const [cost, attempts] = page.findAll('.limits > div').map((one) => one.text())
  expect(cost).not.toContain('platform maximum')
  expect(attempts).toContain('platform maximum')
})

test('a file without limits says it once', async () => {
  await open(makeAgent('coder', { limits: [limit('max_attempts', 3, false), limit('max_changes', 10, false)] }))
  expect(page.get('.agent').text()).toContain('these are the maximums of the platform')
  expect(page.get('.limits').text()).not.toContain('platform maximum')
})

test('a new file appears by itself, and one that is not valid does not hide it', async () => {
  await open(makeAgent('coder'))
  const broken = { name: 'broken', definition: null, problem: 'model: required field is missing' }
  fetched.mockImplementation(async () => Response.json([broken, makeAgent('coder'), makeAgent('tester')]))
  await vi.advanceTimersByTimeAsync(10_000)
  await flushPromises()
  expect(page.findAll('.agent h2').map((title) => title.text())).toEqual(['broken', 'coder', 'tester'])
  expect(page.get('.agent .error').text()).toBe('model: required field is missing')
})

test('nothing can be edited', async () => {
  await open(makeAgent('coder'))
  expect(page.findAll('input, textarea, select, button, form, [contenteditable]')).toHaveLength(0)
})

test('a limit has its unit, and a new one keeps its name', () => {
  expect(describeLimit(limit('max_read_bytes', 300_000)).value).toBe('300 kB')
  expect(describeLimit(limit('max_output_tokens', 32_000)).value).toBe('32,000')
  expect(describeLimit(limit('max_steps', 5))).toEqual({ label: 'max_steps', value: '5' })
})
