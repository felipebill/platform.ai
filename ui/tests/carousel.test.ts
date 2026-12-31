import { type DOMWrapper, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { nextTick } from 'vue'
import RunTimeline from '../src/components/RunTimeline.vue'
import { tell } from '../src/timeline'
import { PIPELINE, makeStep } from './make'

// jsdom has no layout, so each step here is 100 px wide, and the screen is 350 px.
const STEP = 100
const SCREEN = 350
let page: VueWrapper<InstanceType<typeof RunTimeline>>
let isCalm = false
const scrollTo = vi.fn<(options: ScrollToOptions) => void>()

const box = () => page.get<HTMLElement>('.timeline')
const visits = () => page.findAll<HTMLElement>('button.visit')
const seen = () => page.findAll('.little .seen').length
const button = (name: string) => page.get(`[aria-label="${name}"]`)
const chosen = () => page.emitted('select')?.at(-1)?.[0]
async function wait() {
  await nextTick()
  await nextTick()
}
async function open(amount: number, selected = 1) {
  const steps = Array.from({ length: amount }, (_, n) => makeStep(`step ${n + 1}`))
  page = mount(RunTimeline, {
    props: { timeline: tell(steps, PIPELINE), selected, isOver: true },
    attachTo: document.body,
  })
  await wait()
}
const mouse = (type: string, clientX: number, buttons = 1) =>
  Object.assign(new MouseEvent(type, { clientX, buttons, bubbles: true }), { pointerType: 'mouse' })
async function drag(from: DOMWrapper<HTMLElement>, by: number) {
  from.element.dispatchEvent(mouse('pointerdown', 200))
  window.dispatchEvent(mouse('pointermove', 200 + by))
  window.dispatchEvent(mouse('pointerup', 200 + by, 0))
  from.element.dispatchEvent(new MouseEvent('click', { bubbles: true, detail: 1 }))
  await wait()
}

beforeEach(() => {
  isCalm = false
  vi.stubGlobal('matchMedia', () => ({ matches: isCalm }))
  Element.prototype.scrollTo = function (this: Element, options: unknown) {
    scrollTo(options as ScrollToOptions)
    this.scrollLeft = Math.max(0, (options as ScrollToOptions).left!)
    this.dispatchEvent(new Event('scroll'))
  } as typeof Element.prototype.scrollTo
  vi.spyOn(Element.prototype, 'clientWidth', 'get').mockReturnValue(SCREEN)
  vi.spyOn(Element.prototype, 'scrollWidth', 'get').mockImplementation(function (this: Element) {
    return Math.max(SCREEN, this.querySelectorAll('button.visit').length * STEP)
  })
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    if (!this.matches('button.visit')) return new DOMRect(0, 0, SCREEN, 100)
    const place = [...document.querySelectorAll('button.visit')].indexOf(this)
    return new DOMRect(place * STEP - this.closest('.timeline')!.scrollLeft, 0, STEP, 100)
  })
})
afterEach(() => {
  page.unmount()
  scrollTo.mockReset()
  vi.unstubAllGlobals()
})

test('steps that fit have no buttons', async () => {
  await open(3)
  expect(page.find('.move').exists()).toBe(false)
  expect(page.find('.little').exists()).toBe(false)
})

test('the buttons move the steps, and stop at the ends', async () => {
  await open(10)
  expect(page.get('.move').text()).toBe('4 of 10 steps on the screen')
  expect(button('Earlier steps').attributes('aria-disabled')).toBe('true')
  await button('Later steps').trigger('click')
  expect(scrollTo).toHaveBeenLastCalledWith({ left: 280, behavior: 'smooth' })
  await wait()
  expect(button('Earlier steps').attributes('aria-disabled')).toBe('false')
  box().element.scrollLeft = 650
  await box().trigger('scroll')
  expect(button('Later steps').attributes('aria-disabled')).toBe('true')
})

test('the open step of a link is on the screen at once', async () => {
  await open(10, 9)
  expect(scrollTo).toHaveBeenCalledExactlyOnceWith({ left: 675, behavior: 'instant' })
  await page.setProps({ selected: 1 })
  await wait()
  expect(scrollTo.mock.lastCall![0].behavior).toBe('smooth')
  expect(box().element.scrollLeft).toBe(0)
})

test('nothing slides for who asked for less motion', async () => {
  isCalm = true
  await open(10)
  await button('Later steps').trigger('click')
  expect(scrollTo).toHaveBeenLastCalledWith({ left: 280, behavior: 'instant' })
})

test('the arrows go to the step before or after', async () => {
  await open(10, 4)
  visits()[3]!.element.focus()
  await visits()[3]!.trigger('keydown', { key: 'ArrowRight' })
  expect(chosen()).toBe(5)
  expect(document.activeElement).toBe(visits()[4]!.element)
  await visits()[4]!.trigger('keydown', { key: 'ArrowLeft', altKey: true })
  expect(chosen()).toBe(5)
  await visits()[0]!.trigger('focus')
  visits()[0]!.element.focus()
  await visits()[0]!.trigger('keydown', { key: 'ArrowLeft' })
  expect(chosen()).toBe(5)
})

test('a drag moves the steps and opens none', async () => {
  await open(10)
  await drag(visits()[2]!, -150)
  expect(box().element.scrollLeft).toBe(150)
  expect(chosen()).toBeUndefined()
  // A hand that is not still.
  await drag(visits()[2]!, 3)
  expect(chosen()).toBe(3)
  // The keyboard after a drag.
  window.dispatchEvent(mouse('pointermove', 900))
  expect(box().element.scrollLeft).toBe(150)
})

test('the strip shows what is on the screen, and goes to a step', async () => {
  await open(10)
  expect(seen()).toBe(4)
  await page.findAll('.little button')[9]!.trigger('click')
  expect(scrollTo.mock.lastCall![0].left).toBe(775)
  expect(chosen()).toBeUndefined()
  await page.setProps({ timeline: tell(Array.from({ length: 12 }, (_, n) => makeStep(`${n}`)), PIPELINE) })
  await wait()
  expect(page.findAll('.little button')).toHaveLength(12)
})
