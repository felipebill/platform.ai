import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { RunList } from '../src/api'
import App from '../src/App.vue'
import { routes } from '../src/router'
import { makeList } from './make'

const fetched = vi.fn<(path: string) => Promise<Response>>()
let page: VueWrapper

const answer = (list: RunList) => fetched.mockImplementation(async () => Response.json(list))

async function open(path = '/') {
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push(path)
  page = mount(App, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
  return router
}

function hide(hidden: boolean) {
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(hidden)
  document.dispatchEvent(new Event('visibilitychange'))
}

const wait = async (ms: number) => {
  await vi.advanceTimersByTimeAsync(ms)
  await flushPromises()
}
const chip = (name: string) => page.findAll('.chips button').find((button) => button.text().startsWith(name))!
const titles = () => page.findAll('.runs .what > a').map((link) => link.element.firstChild?.textContent)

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

test('a run shows its issue, agent, state, cost, time and pull request', async () => {
  answer(makeList({ pull_request: 145, cost: 0.3977619, seconds: 172.8 }))
  await open()
  const run = page.get('.runs li')
  for (const text of ['Add a health check', '#12', 'coder', 'Finished', 'US$ 0.3978', '2 min 53 s', 'PR 145'])
    expect(run.text()).toContain(text)
  expect(run.findAll('a').map((link) => link.attributes('href'))).toEqual([
    '/runs/12-1f3a9c07',
    'https://github.com/someone/project/issues/12',
    'https://github.com/someone/project/pull/145',
  ])
})

test('a run between two attempts goes on by itself', async () => {
  const at = new Date(2026, 11, 29, 11, 27, 24).toISOString()
  const run = { state: 'trying again', step: 'review', reason: 'Cannot reach the gateway' } as const
  answer(makeList({ ...run, retry: { at, attempt: 2, max_attempts: 3 } }))
  await open()
  expect(page.get('.needs').text()).toContain('0 need you')
  const row = page.get('.runs li').text()
  for (const text of ['Trying again', 'in the step review', run.reason, 'Attempt 2 of 3 starts by itself at 11:27:24.'])
    expect(row).toContain(text)
  await wait(2000)
  expect(fetched).toHaveBeenCalledTimes(2)
})

test('what needs you comes first', async () => {
  answer(makeList({ title: 'A plan', state: 'waiting for a person', step: 'approve' }, { issue: 13 }))
  await open()
  expect(page.get('.readout').text()).toBe('1 needs you')
  expect(page.get('.needs a').text()).toContain('The plan waits for your answer')
  expect(page.get('.needs a').attributes('href')).toBe('/approvals#run-12-1f3a9c07')
  expect(titles()).toEqual(['A plan', 'Add a health check'])
})

test('nothing needs you', async () => {
  answer(makeList({}))
  await open()
  expect(page.get('.readout').text()).toBe('0 need you')
  expect(page.text()).toContain('The agents can go on without you.')
})

test('a filter shows one state, and stays in the address', async () => {
  answer(makeList({ title: 'Good' }, { title: 'Bad', state: 'failed', reason: 'Too many calls' }))
  const router = await open()
  await chip('Failed 1').trigger('click')
  await flushPromises()
  expect(titles()).toEqual(['Bad'])
  expect(page.get('.runs').text()).toContain('Too many calls')
  expect(chip('Failed').attributes('aria-pressed')).toBe('true')
  expect(router.currentRoute.value.fullPath).toBe('/?state=failed')
  await chip('All 2').trigger('click')
  await flushPromises()
  expect(titles()).toEqual(['Good', 'Bad'])
})

test('an address with a filter works, and a state that does not exist shows all', async () => {
  answer(makeList({}))
  await open('/?state=cancelled')
  expect(page.text()).toContain('No run in this state.')
  page.unmount()
  await open('/?state=toString')
  expect(titles()).toHaveLength(1)
})

test('the list updates by itself, faster while a run is going', async () => {
  answer(makeList({ state: 'running', step: 'code' }))
  await open()
  expect(page.get('.runs').text()).toContain('in the step code')
  answer(makeList({}))
  await wait(2_000)
  expect(page.get('.runs').text()).toContain('Finished')
  expect(fetched).toHaveBeenCalledTimes(2)
  await wait(9_000)
  expect(fetched).toHaveBeenCalledTimes(2)
  await wait(1_000)
  expect(fetched).toHaveBeenCalledTimes(3)
})

test('a hidden page asks nothing, and updates when it is back', async () => {
  answer(makeList({ state: 'running' }))
  await open()
  hide(true)
  await wait(60_000)
  expect(fetched).toHaveBeenCalledTimes(1)
  hide(false)
  await flushPromises()
  expect(fetched).toHaveBeenCalledTimes(2)
})

test('the last answer stays when the server stops', async () => {
  answer(makeList({ state: 'running' }))
  await open()
  fetched.mockRejectedValue(new TypeError('Failed to fetch'))
  await wait(2_000)
  expect(page.get('[role=alert]').text()).toContain('nobody answers')
  expect(titles()).toHaveLength(1)
  answer(makeList({}))
  await page.get('[role=alert] button').trigger('click')
  await flushPromises()
  expect(page.find('[role=alert]').exists()).toBe(false)
})

test('an error of the first answer says what happened', async () => {
  fetched.mockImplementation(async () => Response.json({ detail: 'Postgres does not answer' }, { status: 503 }))
  await open()
  expect(page.get('[role=alert]').text()).toContain('Postgres does not answer')
})

test('a text is never HTML', async () => {
  answer(makeList({ title: '<img src=x onerror=alert(1)>', state: 'failed', reason: '<script>alert(1)</script>' }))
  await open()
  expect(page.find('img, script').exists()).toBe(false)
  expect(titles()).toEqual(['<img src=x onerror=alert(1)>'])
})

test('it says when there are more runs than it shows', async () => {
  answer({ ...makeList({}), counts: { finished: 700 } })
  await open()
  expect(page.text()).toContain('Only 1 of 700 runs are here.')
})

test('another address says that there is no page', async () => {
  await open('/nothing/here')
  expect(page.text()).toContain('This page does not exist')
  expect(fetched).not.toHaveBeenCalled()
})
