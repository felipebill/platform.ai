import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import type { PauseState } from '../src/api'
import PauseBar from '../src/components/PauseBar.vue'

vi.unmock('../src/components/PauseBar.vue')

const fetched = vi.fn<(path: string, options?: RequestInit) => Promise<Response>>()
let page: VueWrapper
let state: PauseState
let sent: unknown[]
let problem: string

async function serve(_: string, options?: RequestInit) {
  if (options?.method === 'POST') {
    const body = JSON.parse(options.body as string)
    sent.push(body)
    if (problem) return Response.json({ detail: problem }, { status: 502 })
    state = { pause: body.paused ? { by: 'ana', at: '2026-12-30T10:05:00' } : null }
  }
  return Response.json(state)
}
async function open() {
  page = mount(PauseBar, { attachTo: document.body })
  await flushPromises()
}

beforeEach(() => {
  vi.useFakeTimers({ now: new Date('2026-12-30T12:00:00') })
  vi.stubGlobal('fetch', fetched.mockImplementation(serve))
  state = { pause: null }
  sent = []
  problem = ''
})
afterEach(() => {
  page.unmount()
  fetched.mockReset()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

test('one button pauses, and the same one ends the pause', async () => {
  await open()
  const button = page.get('button')
  expect(page.text()).toBe('Pause all the agents')
  button.element.focus()
  void button.trigger('click')
  await button.trigger('click')
  await flushPromises()
  expect(sent).toEqual([{ paused: true }])
  expect(page.get('[role=status]').text().replace(/\s+/g, ' ')).toContain('paused. Today 10:05, by ana.')
  expect(button.text()).toBe('Unpause')
  expect(document.activeElement).toBe(button.element)
  await button.trigger('click')
  await flushPromises()
  expect(sent).toEqual([{ paused: true }, { paused: false }])
  expect(page.text()).toBe('Pause all the agents')
})

test('a pause of another terminal appears by itself', async () => {
  await open()
  state = { pause: { by: 'rui', at: '2026-12-29T09:00:00' } }
  await vi.advanceTimersByTimeAsync(10_000)
  expect(page.text()).toContain('Yesterday 09:00, by rui')
})

test('a pause that failed says why', async () => {
  await open()
  problem = 'the database is down'
  await page.get('button').trigger('click')
  await flushPromises()
  expect(page.get('[role=alert]').text()).toBe('The agents were not paused: the database is down.')
  expect(page.get('button').text()).toBe('Pause all the agents')
})

test('there is no button before the state is known', async () => {
  fetched.mockRejectedValue(new TypeError('Failed to fetch'))
  await open()
  expect(page.find('button').exists()).toBe(false)
})
