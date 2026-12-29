import { nextTick, onBeforeUnmount, onMounted, reactive, type Ref, watch } from 'vue'

/** How much of the screen one button moves. The rest shows where the person was. */
const PART = 0.8
/** The sides fade, so a step there is hard to read. */
const EDGE = 44
/** A click with a hand that is not still is not a drag. */
const DRAG = 5
const calm = () => !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches

/** Moves what does not fit in `box` sideways. `find` gives its items, in order. */
export function useCarousel(box: Readonly<Ref<HTMLElement | null>>, find: () => HTMLElement[]) {
  const view = reactive({ isLong: false, hasBefore: false, hasAfter: false, seen: [] as boolean[] })

  function look() {
    if (!box.value) return
    const { scrollLeft, scrollWidth, clientWidth } = box.value
    // The browser rounds each number by itself.
    const end = scrollWidth - clientWidth - 1
    view.isLong = end > 1
    view.hasBefore = view.isLong && scrollLeft > 1
    view.hasAfter = view.isLong && scrollLeft < end
    const frame = box.value.getBoundingClientRect()
    view.seen = find().map((item) => {
      const { left, width } = item.getBoundingClientRect()
      const middle = left + width / 2
      return middle >= frame.left && middle <= frame.right
    })
  }

  const go = (left: number, isAtOnce = false) => box.value?.scrollTo({ left, behavior: isAtOnce || calm() ? 'instant' : 'smooth' })
  const move = (side: -1 | 1) => box.value && go(box.value.scrollLeft + side * box.value.clientWidth * PART)
  function center(item: HTMLElement, isAtOnce = false) {
    if (!box.value) return
    const [frame, place] = [box.value.getBoundingClientRect(), item.getBoundingClientRect()]
    go(box.value.scrollLeft + place.left - frame.left - (frame.width - place.width) / 2, isAtOnce)
  }
  /** Moves only when a part of the item is not easy to see. */
  function show(item: HTMLElement, isAtOnce = false) {
    if (!box.value) return
    const [frame, place] = [box.value.getBoundingClientRect(), item.getBoundingClientRect()]
    const { hasBefore, hasAfter } = view
    if (place.left < frame.left + (hasBefore ? EDGE : 0) || place.right > frame.right - (hasAfter ? EDGE : 0)) center(item, isAtOnce)
  }

  // A finger already moves it, so only the mouse needs help.
  let start: { x: number; left: number } | null = null
  let isDrag = false
  function press(event: PointerEvent) {
    isDrag = false
    if (event.pointerType !== 'mouse' || event.button !== 0 || !box.value || !view.isLong) return
    start = { x: event.clientX, left: box.value.scrollLeft }
  }
  function drag(event: PointerEvent) {
    if (!start || !box.value) return
    // The button was released outside of the window.
    if (!event.buttons) return release()
    const by = event.clientX - start.x
    if (Math.abs(by) > DRAG) isDrag = true
    if (isDrag) box.value.scrollLeft = start.left - by
  }
  const release = () => (start = null)
  /** The browser sends a click at the end of a drag too. */
  function stopClick(event: MouseEvent) {
    // The keyboard sends a click without a press before it.
    if (isDrag && event.detail) {
      event.stopPropagation()
      event.preventDefault()
    }
    isDrag = false
  }

  let sizes: ResizeObserver | undefined
  onMounted(() => {
    look()
    sizes = new ResizeObserver(look)
    if (box.value) sizes.observe(box.value)
    window.addEventListener('pointermove', drag)
    window.addEventListener('pointerup', release)
    window.addEventListener('pointercancel', release)
  })
  onBeforeUnmount(() => {
    sizes?.disconnect()
    window.removeEventListener('pointermove', drag)
    window.removeEventListener('pointerup', release)
    window.removeEventListener('pointercancel', release)
  })
  /** After the items change. */
  const follow = (source: () => unknown) =>
    watch(source, async () => {
      await nextTick()
      look()
    })

  return { view, look, move, center, show, press, stopClick, follow }
}
