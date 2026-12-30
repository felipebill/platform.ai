import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { createMemoryHistory, createRouter, type Router } from 'vue-router'
import type { AgentChange, AgentForm } from '../src/api'
import App from '../src/App.vue'
import { routes } from '../src/router'

const fetched = vi.fn<(path: string, options?: RequestInit) => Promise<Response>>()
let page: VueWrapper
let router: Router
let sent: [string, AgentForm][]
let change: AgentChange
let refusal: string

const CODER: AgentForm = {
  name: 'coder',
  description: 'Implements an issue',
  model: 'default',
  prompt: '# Coder\n',
  tools: ['get_file_contents'],
  limits: { max_cost: 0.25 },
  base: '0123456789abcdef',
}
const OPTIONS = {
  tools: ['get_file_contents', 'get_repository_tree'],
  limits: [
    { name: 'max_attempts', maximum: 3, is_whole: true },
    { name: 'max_cost', maximum: 1, is_whole: false },
  ],
}
const FILE = { path: 'agents/definitions/coder.yaml', diff: '--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new' }

async function serve(path: string, options?: RequestInit) {
  if (options?.method === 'POST') {
    sent.push([path, JSON.parse(options.body as string)])
    if (refusal) return Response.json({ detail: refusal }, { status: 409 })
    if (path === '/api/agents/check') return Response.json(change)
    return Response.json({ number: 210, url: 'https://github.com/felipebill/platform.ai/pull/210' })
  }
  if (path === '/api/agent-options') return Response.json(OPTIONS)
  return Response.json(path.endsWith('/form') ? CODER : [])
}
async function open(path: string) {
  router = createRouter({ history: createMemoryHistory(), routes })
  await router.push(path)
  page = mount(App, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
}
async function check() {
  await page.get('form').trigger('submit')
  await flushPromises()
}

beforeEach(() => {
  vi.stubGlobal('fetch', fetched.mockImplementation(serve))
  sent = []
  refusal = ''
  change = { problems: [], files: [FILE] }
})
afterEach(() => {
  page.unmount()
  fetched.mockReset()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

test('an edit starts from GitHub, shows the changes and opens a pull request', async () => {
  await open('/agents/coder/edit')
  expect(page.find('#name').exists()).toBe(false)
  expect(page.get<HTMLTextAreaElement>('#prompt').element.value).toBe('# Coder\n')
  expect(page.get<HTMLInputElement>('#max_attempts').element.value).toBe('')
  await page.get('#max_cost').setValue('0.5')
  await check()
  const expected = { ...CODER, limits: { max_cost: 0.5 } }
  expect(sent).toEqual([['/api/agents/check', expected]])
  expect(page.get('.diff').text()).toContain('+new')
  expect(document.activeElement).toBe(page.get('.review').element)
  void page.get('.review button').trigger('click')
  await page.get('.review button').trigger('click')
  await flushPromises()
  expect(sent.slice(1)).toEqual([['/api/agents', expected]])
  expect(page.get('.review a').attributes('href')).toBe('https://github.com/felipebill/platform.ai/pull/210')
  // Nothing is lost now.
  const confirm = vi.spyOn(window, 'confirm')
  await router.push('/agents')
  expect(confirm).not.toHaveBeenCalled()
})

test('a limit that was cleared goes back to the maximum', async () => {
  await open('/agents/coder/edit')
  await page.get('#max_cost').setValue('')
  await check()
  expect(sent[0]?.[1].limits).toEqual({})
})

test('each problem is in its field, and there is nothing to publish', async () => {
  await open('/agents/new')
  change = {
    files: [],
    problems: [
      { field: 'name', text: 'use small letters' },
      { field: 'limits.max_cost', text: 'must be between 0 and 1' },
      { field: '', text: 'nothing changed' },
    ],
  }
  await page.get('#max_cost').setValue('9')
  await check()
  expect(sent[0]?.[1]).toMatchObject({ base: '', limits: { max_cost: 9 }, tools: OPTIONS.tools })
  expect(document.activeElement).toBe(page.get('#name').element)
  for (const [id, text] of [['name', 'small letters'], ['max_cost', 'between 0 and 1']] as const) {
    const input = page.get(`#${id}`)
    expect(input.attributes('aria-invalid')).toBe('true')
    const described = input.attributes('aria-describedby')!.split(' ').map((one) => document.getElementById(one)?.textContent)
    expect(described.join(' ')).toContain(text)
  }
  expect(page.get('.review').text()).toContain('nothing changed')
  expect(page.find('.review button').exists()).toBe(false)
})

test('a change in the form hides the changes that were checked', async () => {
  await open('/agents/coder/edit')
  await page.get('#description').setValue('Writes code')
  await check()
  expect(page.find('.diff').exists()).toBe(true)
  await page.get('#description').setValue('Writes good code')
  expect(page.find('.diff').exists()).toBe(false)
})

test('a newer version on GitHub does not take away what the person wrote', async () => {
  await open('/agents/coder/edit')
  await page.get('#prompt').setValue('My text')
  refusal = 'the agent coder changed on GitHub after you opened this page'
  await check()
  expect(page.get('[role=alert]').text()).toContain(refusal)
  expect(page.get<HTMLTextAreaElement>('#prompt').element.value).toBe('My text')
  await page.get('[role=alert] button').trigger('click')
  await flushPromises()
  expect(page.get<HTMLTextAreaElement>('#prompt').element.value).toBe('# Coder\n')
})

test('leaving with changes asks first', async () => {
  await open('/agents/coder/edit')
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  await page.get('#description').setValue('Writes code')
  await router.push('/agents')
  expect(confirm).toHaveBeenCalledOnce()
  expect(router.currentRoute.value.path).toBe('/agents/coder/edit')
})
